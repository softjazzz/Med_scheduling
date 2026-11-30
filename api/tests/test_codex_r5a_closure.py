"""Codex Round-5A Night Governance, Unverified-Night & Compatibility Closure Tests.

Covers all 7 items in Batch R5-A plus Migration 0029 upgrade/downgrade & RLS checks:
1. [P0-1] Home ward looser night governance than target ward (night_interval_hours,
   monthly_night_max, consecutive_night_max) -> strictest threshold enforced on floating nurses
   across joint solve, Home Ward /validate, AND Home Ward /publish without tightening
   non-floating Home Ward nurses.
2. [P0-2] Home ward historical rest cell (OFF) never masks authoritative external-support night
   for T07 consecutive-night cap in BOTH joint solve AND validation.
3. [P0-3] Missing frozen solve_input (input_id IS NULL) or missing shift code never falls back
   to live shift_type.is_night in either direction (night->day or day->night), staying `unknown`
   in SQL audit & Python and triggering HISTORICAL_NIGHT_STATUS_UNVERIFIED.
4. [P0-4] Same-week modification on a published period with an in-period `night_status='unknown'`
   shift: unrelated swap between other nurses SUCCEEDS (200), while assigning that nurse an
   additional night shift breaching 48h interval or monthly night cap REJECTS with
   HISTORICAL_NIGHT_STATUS_UNVERIFIED on /validate, /swaps, and /publish.
5. [P1-7] New snapshot creation does NOT skip user custom hard rule matching legacy `season-0-N`
   + Chinese seasonal label + T03 deny pattern (expands across mid-week season switch in solve,
   save, and /validate).
6. [P1-3] Legacy `cells`-only save against (a) home ward unpublished joint draft with float-out
   service_scope, (b) host ward unpublished joint draft with external support, and (c) version
   containing `night_status='unknown'` rejects with 409 LEGACY_CELLS_WRITE_LOSSY (no new version).
7. [P2-1] GET version detail containing `night_status` posted verbatim to POST /validate returns
   200 (not 422), and client-supplied `night_status='false'` cannot downgrade server-frozen
   `unknown`.
8. Migration 0029 clean upgrade/downgrade (`0028 <-> 0029`) & fail-closed RLS/ACL checks.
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
from nsched_api.db import Database
from nsched_api.domain.joint_snapshot import build_joint_snapshot
from nsched_api.domain.rosters import _infer_frozen_is_night, cells_to_roster
from nsched_api.domain.snapshot import build as build_single_snapshot
from nsched_api.domain.workbench import (
    HISTORICAL_NIGHT_UNVERIFIED_RULE_ID,
    validation,
)
from nsched_api.worker import Worker

OWNER_ROLE = "nsched_owner"
OFF_CODE = OFF["code"]
WEEK1_DATES = [f"2026-12-{d:02d}" for d in range(7, 14)]
WEEK2_DATES = [f"2026-12-{d:02d}" for d in range(14, 21)]
SEASON_DATES = [
    "2026-04-27",
    "2026-04-28",
    "2026-04-29",
    "2026-04-30",
    "2026-05-01",
    "2026-05-02",
    "2026-05-03",
]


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
            "rules": [{"rule": rule, "meta": {"reason": "R5-A测试规则"}} for rule in rules],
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
# 1. [P0-1] Home Ward Has Looser Night Governance Than Target Ward
# ---------------------------------------------------------------------------


def _assert_looser_home_vs_stricter_target_blocked(
    owner: psycopg.Connection,
    client: Any,
    app_dsn: str,
    *,
    tag: str,
    home_gov: dict[str, int],
    target_gov: dict[str, int],
    night_dates: list[str],
    expected_rule_prefix: str,
    check_non_floating_allowed: bool = False,
) -> None:
    env = _setup_org(owner, client, f"r5a-p01-{tag}")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]

    night_22 = {
        "code": "N",
        "display_name": "大夜班",
        "color": "#722ed1",
        "state": "work",
        "is_night": True,
        "segments": [{"start": "22:00", "end": "08:00"}],
        "paid_minutes": 600,
        "tags": ["night"],
    }
    for w_api, wid in ((ha, wa), (hb, wb)):
        _add_shift(w_api, wid, A)
        _add_shift(w_api, wid, night_22)
        _add_shift(w_api, wid, OFF)

    _set_gov(nd, wa, **home_gov)
    _set_gov(nd, wb, **target_gov)

    na1 = _add_staff(ha, wa, "NA1", f"E-P01-{tag}-A1", "浮A1")
    a2 = _add_staff(ha, wa, "A2", f"E-P01-{tag}-A2", "固A2")
    _add_staff(hb, wb, "B1", f"E-P01-{tag}-B1", "护B1")
    _grant_support(dh, dept, na1["id"], wa, wb)

    # Force B1 off all night shifts on target dates and require 1 night on each of night_dates in WB
    # so only NA1 can cover WB's nights on night_dates -> joint solve MUST be infeasible!
    _set_rules(
        hb,
        wb,
        [
            {
                "id": f"need-wb-n-{tag}",
                "template": "T02",
                "priority": "hard",
                "business_label": "B区夜班覆盖",
                "params": {
                    "shifts": {"codes": ["N"]},
                    "dates": {"dates": night_dates},
                    "min": 1,
                },
            },
            {
                "id": f"b1-no-n-{tag}",
                "template": "T03",
                "priority": "hard",
                "business_label": "B1不排夜班",
                "params": {
                    "staff": {"ids": ["B1"]},
                    "shifts": {"codes": ["N"]},
                    "mode": "deny",
                },
            },
        ],
    )

    p_wa = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    p_wb = _add_period(hb, wb, "2026-12-07", "2026-12-13")

    # (1) Joint solve MUST reject (INFEASIBLE)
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
                ward_period_pairs=[(wa, uuid.UUID(p_wa["id"])), (wb, uuid.UUID(p_wb["id"]))],
            )
        parsed = parse_problem(jsnap.problem)
        assert parsed.problem is not None, parsed.issues
        res = solve(parsed.problem, SolveOptions(time_limit_s=5.0))
        assert res.status == "infeasible", (
            f"[{tag}] Joint solve MUST reject looser-home vs stricter-target float nights: "
            f"{res.status}"
        )
    finally:
        db.close()

    # Build a Home Ward A float schedule where NA1 works N in WB on night_dates
    # (first night can be WA, remaining in WB — or all in WB; here first in WA, rest in WB to
    # test cross-ward mixing too!)
    night_set = set(night_dates)
    float_dates = set(night_dates[1:])
    wa_assigns: list[dict[str, Any]] = []
    wa_cells_na1: list[str] = []
    for d in WEEK1_DATES:
        is_n = d in night_set
        scope_id = str(wb) if d in float_dates else str(wa)
        wa_cells_na1.append("N" if is_n else OFF_CODE)
        wa_assigns.append(
            {
                "assignment_id": str(uuid.uuid4()),
                "staff": "NA1",
                "staff_id": na1["id"],
                "date": d,
                "slot": "primary",
                "shift_code": "N" if is_n else OFF_CODE,
                "is_night": is_n,
                "segments": ([{"start": "22:00", "end": "08:00", "day_offset": 0}] if is_n else []),
                "paid_minutes": 600 if is_n else 0,
                "service_scope": {"level": "ward", "id": scope_id},
                "source": "joint_solve",
            }
        )
    for d in WEEK1_DATES:
        wa_assigns.append(
            {
                "assignment_id": str(uuid.uuid4()),
                "staff": "A2",
                "staff_id": a2["id"],
                "date": d,
                "slot": "primary",
                "shift_code": OFF_CODE,
                "is_night": False,
                "segments": [],
                "paid_minutes": 0,
                "service_scope": {"level": "ward", "id": str(wa)},
                "source": "joint_solve",
            }
        )

    # Seed v1 as an unpublished joint draft on Home Ward A so ha (Ward-A-only RLS!) can
    # call public /validate AND /publish against it.
    si_id = uuid.uuid4()
    owner.execute(
        """
        INSERT INTO solve_input
            (id, tenant_id, ward_id, period_id, fingerprint, problem,
             rule_set_version, config_version, requests_version)
        VALUES (%s, %s, %s, %s, %s, '{}'::jsonb, 0, 1, 0)
        """,
        (si_id, env["tenant"], wa, uuid.UUID(p_wa["id"]), f"sha256:p01-{tag}"),
    )
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, input_id, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'joint_solve', %s, %s, %s, 0, 1, 0, 0, true,
             '{}'::jsonb, '[]'::jsonb, false)
        """,
        (
            uuid.uuid4(),
            env["tenant"],
            wa,
            uuid.UUID(p_wa["id"]),
            si_id,
            Jsonb({"NA1": wa_cells_na1, "A2": [OFF_CODE] * 7}),
            Jsonb(wa_assigns),
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1 WHERE id = %s",
        (uuid.UUID(p_wa["id"]),),
    )

    # (2) Home Ward A public /validate (under Ward-A-only head_nurse RLS!) MUST REJECT!
    r_val = ha.post(
        f"/wards/{wa}/periods/{p_wa['id']}/rosters/validate",
        {"base_version": 1, "assignments": wa_assigns},
    )
    assert r_val.status_code == 200, r_val.text
    val_body = r_val.json()
    viol_ids = {v["rule_id"] for v in val_body["violations"]}
    assert val_body["hard_violations"] >= 1, (
        f"[{tag}] Home Ward A /validate MUST reject float schedule: {val_body}"
    )
    assert any(rid.startswith(expected_rule_prefix) for rid in viol_ids), (
        f"[{tag}] Expected {expected_rule_prefix}* violation, got {viol_ids}: {val_body}"
    )

    # (3) Home Ward A public /publish MUST REJECT with 422 PUBLISH_BLOCKED!
    r_pub = ha.post(
        f"/wards/{wa}/periods/{p_wa['id']}/publish",
        {"expected_version": 1, "version": 1},
    )
    assert_problem(r_pub, 422, "PUBLISH_BLOCKED")
    pub_errs = r_pub.json().get("errors") or []
    assert any(str(e.get("rule_id") or "").startswith(expected_rule_prefix) for e in pub_errs), (
        f"[{tag}] Expected {expected_rule_prefix}* in publish errors: {pub_errs}"
    )

    # (4) Optional: verify non-floating Home Ward A nurse A2 is NOT over-tightened!
    if check_non_floating_allowed:
        ok_assigns: list[dict[str, Any]] = []
        for d in WEEK1_DATES:
            # NA1 floats to WB on only 1 night (2026-12-09) -> obeys WB's 48h!
            na_n = d == "2026-12-09"
            ok_assigns.append(
                {
                    "assignment_id": str(uuid.uuid4()),
                    "staff": "NA1",
                    "staff_id": na1["id"],
                    "date": d,
                    "slot": "primary",
                    "shift_code": "N" if na_n else OFF_CODE,
                    "is_night": na_n,
                    "segments": (
                        [{"start": "22:00", "end": "08:00", "day_offset": 0}] if na_n else []
                    ),
                    "paid_minutes": 600 if na_n else 0,
                    "service_scope": {"level": "ward", "id": str(wb) if na_n else str(wa)},
                    "source": "joint_solve",
                }
            )
            # Non-floating A2 works WA-only nights on Mon & Wed (38h apart) -> obeys WA's 12h!
            a2_n = d in night_set
            ok_assigns.append(
                {
                    "assignment_id": str(uuid.uuid4()),
                    "staff": "A2",
                    "staff_id": a2["id"],
                    "date": d,
                    "slot": "primary",
                    "shift_code": "N" if a2_n else OFF_CODE,
                    "is_night": a2_n,
                    "segments": (
                        [{"start": "22:00", "end": "08:00", "day_offset": 0}] if a2_n else []
                    ),
                    "paid_minutes": 600 if a2_n else 0,
                    "service_scope": {"level": "ward", "id": str(wa)},
                    "source": "manual",
                }
            )
        r_ok = ha.post(
            f"/wards/{wa}/periods/{p_wa['id']}/rosters/validate",
            {"base_version": 1, "assignments": ok_assigns},
        )
        assert r_ok.status_code == 200, r_ok.text
        assert r_ok.json()["hard_violations"] == 0, (
            f"Non-floating Ward A nurse A2 must NOT be over-tightened by Ward B: {r_ok.json()}"
        )


def test_r5a_p0_1_home_ward_looser_night_governance_enforces_target_ward_strictest(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """P0-1: Home Ward A looser night_interval_hours (12 vs 48), monthly_night_max (10 vs 2),
    and consecutive_night_max (3 vs 1) MUST all be blocked across joint solve, Home Ward A
    /validate, AND Home Ward A /publish without tightening non-floating Ward A nurses."""
    # Case 1: night_interval_hours 12h (Home) vs 48h (Target) -> 38h apart blocked
    _assert_looser_home_vs_stricter_target_blocked(
        owner,
        client,
        app_dsn,
        tag="interval",
        home_gov={"night_interval_hours": 12, "monthly_night_max": 10, "consecutive_night_max": 3},
        target_gov={
            "night_interval_hours": 48,
            "monthly_night_max": 10,
            "consecutive_night_max": 3,
        },
        night_dates=["2026-12-07", "2026-12-09"],
        expected_rule_prefix="gov-night-interval",
        check_non_floating_allowed=True,
    )
    # Case 2: monthly_night_max 10 (Home) vs 2 (Target) -> 3 nights blocked
    _assert_looser_home_vs_stricter_target_blocked(
        owner,
        client,
        app_dsn,
        tag="monthly",
        home_gov={"night_interval_hours": 12, "monthly_night_max": 10, "consecutive_night_max": 3},
        target_gov={"night_interval_hours": 12, "monthly_night_max": 2, "consecutive_night_max": 3},
        night_dates=["2026-12-07", "2026-12-09", "2026-12-11"],
        expected_rule_prefix="gov-monthly-night-max",
    )
    # Case 3: consecutive_night_max 3 (Home) vs 1 (Target) -> 2 consecutive nights blocked
    _assert_looser_home_vs_stricter_target_blocked(
        owner,
        client,
        app_dsn,
        tag="consec",
        home_gov={"night_interval_hours": 12, "monthly_night_max": 10, "consecutive_night_max": 3},
        target_gov={
            "night_interval_hours": 12,
            "monthly_night_max": 10,
            "consecutive_night_max": 1,
        },
        night_dates=["2026-12-07", "2026-12-08"],
        expected_rule_prefix="gov-consecutive-night-max",
    )


# ---------------------------------------------------------------------------
# 2. [P0-2] Home Ward Historical Rest Cell (OFF) Masking External-Support Night (T07)
# ---------------------------------------------------------------------------


def test_r5a_p0_2_home_off_never_masks_external_support_night_for_t07(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """P0-2: Sunday Home Ward = OFF + Host Ward C = published external N, with valid night
    interval (12h so 48h does NOT trigger) and consecutive_night_max = 1 -> Monday N MUST be
    blocked by T07 in BOTH joint solve AND validation!"""
    env = _setup_org(owner, client, "r5a-p02-off-mask-t07")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]
    wc = admin.create_ward(
        owner, env["tenant"], "WC", "外援二区", [env["campus"]], department_id=dept
    )
    hc_uid = admin.create_user(owner, env["tenant"], "C区护长", "head_nurse", [wc])
    hc = Api(client, admin.issue_token(owner, hc_uid))

    _add_shift(ha, wa, A)
    _add_shift(ha, wa, OFF)
    for w_api, wid in ((hb, wb), (hc, wc)):
        _add_shift(w_api, wid, A)
        _add_shift(w_api, wid, N)
        _add_shift(w_api, wid, OFF)

    # 12h interval (so Sunday 22:00-08:00 -> Monday 22:00-08:00 has 14h >= 12h, T05 passes!)
    # ONLY T07 consecutive_night_max=1 should block Monday!
    _set_gov(nd, wb, night_interval_hours=12, monthly_night_max=8, consecutive_night_max=1)

    na1 = _add_staff(ha, wa, "NA1", "E-P02-NA1", "护A1")
    b1 = _add_staff(hb, wb, "B1", "E-P02-B1", "护B1")
    _grant_support(dh, dept, na1["id"], wa, wb)
    _grant_support(dh, dept, na1["id"], wa, wc)

    p_wa_w1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    p_wc_w1 = _add_period(hc, wc, "2026-12-07", "2026-12-13")
    p_wa_w2 = _add_period(ha, wa, "2026-12-14", "2026-12-20")
    p_wb_w2 = _add_period(hb, wb, "2026-12-14", "2026-12-20")

    # Home Ward A publishes OFF on Sunday 2026-12-13 (all week OFF)
    wa_pub = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "NA1",
            "staff_id": na1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": OFF_CODE,
            "is_night": False,
            "segments": [],
            "paid_minutes": 0,
            "service_scope": {"level": "ward", "id": str(wa)},
            "source": "manual",
        }
        for d in WEEK1_DATES
    ]
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'manual', %s, %s, 0, 1, 0, 0, true, '{}'::jsonb, '[]'::jsonb, false)
        """,
        (
            uuid.uuid4(),
            env["tenant"],
            wa,
            uuid.UUID(p_wa_w1["id"]),
            Jsonb({"NA1": [OFF_CODE] * 7}),
            Jsonb(wa_pub),
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (uuid.UUID(p_wa_w1["id"]),),
    )

    # Host Ward C publishes external-support night N on Sunday 2026-12-13 for NA1!
    wc_pub = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "NA1",
            "staff_id": na1["id"],
            "home_ward_id": str(wa),
            "date": "2026-12-13",
            "slot": "primary",
            "shift_code": "N",
            "is_night": True,
            "is_external_support": True,
            "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
            "paid_minutes": 600,
            "service_scope": {"level": "ward", "id": str(wc)},
            "source": "manual",
        }
    ]
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'manual', '{}'::jsonb, %s, 0, 1, 0, 0, true,
             '{}'::jsonb, '[]'::jsonb, false)
        """,
        (uuid.uuid4(), env["tenant"], wc, uuid.UUID(p_wc_w1["id"]), Jsonb(wc_pub)),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (uuid.UUID(p_wc_w1["id"]),),
    )

    # Require 1 night on Monday 2026-12-14 in WB and ban B1 from N -> only NA1 can take Monday N!
    _set_rules(
        hb,
        wb,
        [
            {
                "id": "need-wb-mon-n",
                "template": "T02",
                "priority": "hard",
                "business_label": "周一夜班覆盖",
                "params": {
                    "shifts": {"codes": ["N"]},
                    "dates": {"dates": ["2026-12-14"]},
                    "min": 1,
                },
            },
            {
                "id": "b1-no-n",
                "template": "T03",
                "priority": "hard",
                "business_label": "B1不排夜班",
                "params": {"staff": {"ids": ["B1"]}, "shifts": {"codes": ["N"]}, "mode": "deny"},
            },
        ],
    )

    db = Database(app_dsn)
    db.open()
    try:
        # (1) Joint solve MUST be INFEASIBLE (Sunday external N + Monday N violates T07 max_run=1!)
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
                ward_period_pairs=[(wa, uuid.UUID(p_wa_w2["id"])), (wb, uuid.UUID(p_wb_w2["id"]))],
            )
        parsed = parse_problem(jsnap.problem)
        assert parsed.problem is not None, parsed.issues
        res = solve(parsed.problem, SolveOptions(time_limit_s=5.0))
        assert res.status == "infeasible", (
            f"Joint solve MUST block Monday N via T07 despite Home Ward Sunday OFF: {res.status}"
        )

        # (2) Ward B revalidation MUST reject Monday N with gov-consecutive-night-max (T07)!
        with db.tx(
            env["tenant"],
            read_ward_ids=[wb],
            write_ward_ids=[wb],
            actor_role="head_nurse",
        ) as conn:
            p_wb2_row = conn.execute(
                "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p_wb_w2["id"]),)
            ).fetchone()
            assert p_wb2_row is not None
            prob_wb2 = parse_problem(build_single_snapshot(conn, wb, p_wb2_row).problem).problem
            assert prob_wb2 is not None
            val_wb = validation(
                prob_wb2,
                cells_to_roster({"B1": [OFF_CODE] * 7}, date(2026, 12, 14)),
                assignments=[
                    {
                        "staff": "B1",
                        "staff_id": b1["id"],
                        "date": d,
                        "slot": "primary",
                        "shift_code": OFF_CODE,
                        "service_scope": {"level": "ward", "id": str(wb)},
                    }
                    for d in WEEK2_DATES
                ]
                + [
                    {
                        "staff": "NA1",
                        "staff_id": na1["id"],
                        "home_ward_id": str(wa),
                        "date": "2026-12-14",
                        "slot": "primary",
                        "shift_code": "N",
                        "is_night": True,
                        "is_external_support": True,
                        "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
                        "service_scope": {"level": "ward", "id": str(wb)},
                    }
                ],
                ward_id=wb,
                conn=conn,
            )
            viol_wb = {v["rule_id"] for v in val_wb["violations"]}
            assert "gov-consecutive-night-max" in viol_wb, (
                f"Ward B validation MUST reject Monday N via T07: {val_wb}"
            )

        # (3) Home Ward A float-out revalidation MUST ALSO reject Monday N with T07!
        with db.tx(
            env["tenant"],
            read_ward_ids=[wa],
            write_ward_ids=[wa],
            actor_role="head_nurse",
        ) as conn:
            p_wa2_row = conn.execute(
                "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p_wa_w2["id"]),)
            ).fetchone()
            assert p_wa2_row is not None
            prob_wa2 = parse_problem(build_single_snapshot(conn, wa, p_wa2_row).problem).problem
            assert prob_wa2 is not None
            val_wa = validation(
                prob_wa2,
                cells_to_roster({"NA1": ["N"] + [OFF_CODE] * 6}, date(2026, 12, 14)),
                assignments=[
                    {
                        "staff": "NA1",
                        "staff_id": na1["id"],
                        "date": d,
                        "slot": "primary",
                        "shift_code": "N" if d == "2026-12-14" else OFF_CODE,
                        "is_night": d == "2026-12-14",
                        "segments": (
                            [{"start": "22:00", "end": "08:00", "day_offset": 0}]
                            if d == "2026-12-14"
                            else []
                        ),
                        "service_scope": {
                            "level": "ward",
                            "id": str(wb) if d == "2026-12-14" else str(wa),
                        },
                    }
                    for d in WEEK2_DATES
                ],
                ward_id=wa,
                conn=conn,
            )
            viol_wa = {v["rule_id"] for v in val_wa["violations"]}
            assert any(r.startswith("gov-consecutive-night-max") for r in viol_wa), (
                f"Home Ward A float-out validation MUST reject Monday N via T07: {val_wa}"
            )
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 3. [P0-3] Missing Frozen solve_input (input_id IS NULL) or Missing Shift Code
# ---------------------------------------------------------------------------


def test_r5a_p0_3_missing_solve_input_never_falls_back_to_live_template(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """P0-3: When roster_version.input_id IS NULL (or shift_code missing from solve_input),
    mutating live shift_type.is_night in EITHER direction (night->day or day->night) MUST NOT
    be trusted by SQL audit or Python _infer_frozen_is_night — it stays `unknown` and triggers
    HISTORICAL_NIGHT_STATUS_UNVERIFIED."""
    # (0) Unit test Python _infer_frozen_is_night with input_shift=None in BOTH directions
    assert (
        _infer_frozen_is_night(
            {
                "shift_code": "EV",
                "slot": "primary",
                "segments": [{"start": "16:00", "end": "23:00"}],
            },
            input_shift=None,
            current_shift={"code": "EV", "state": "work", "is_night": False, "tags": ["day"]},
        )
        is None
    )
    assert (
        _infer_frozen_is_night(
            {
                "shift_code": "A",
                "slot": "primary",
                "segments": [{"start": "08:00", "end": "16:00"}],
            },
            input_shift=None,
            current_shift={"code": "A", "state": "work", "is_night": True, "tags": ["night"]},
        )
        is None
    )

    # (1) Direction A: input_id = NULL, legacy EV (16:00-23:00, no is_night) -> live EV mutated
    #     to day (is_night=False) -> SQL returns 'unknown' & Week 2 blocks with UNVERIFIED!
    env_a = _setup_org(owner, client, "r5a-p03-null-input-n2d")
    wa, ha, nd = env_a["wa"], env_a["ha"], env_a["nd"]
    ev_shift = {
        "code": "EV",
        "display_name": "小夜班",
        "color": "#722ed1",
        "state": "work",
        "is_night": True,
        "segments": [{"start": "16:00", "end": "23:00"}],
        "paid_minutes": 420,
        "tags": [],
    }
    ev_created = _add_shift(ha, wa, ev_shift)
    _add_shift(ha, wa, N)
    _add_shift(ha, wa, OFF)
    _set_gov(nd, wa, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=2)
    n1 = _add_staff(ha, wa, "N1", "E-P03A-1", "护1")
    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    p2 = _add_period(ha, wa, "2026-12-14", "2026-12-20")

    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, input_id, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'manual', NULL, %s, %s, 0, 1, 0, 0, true,
             '{}'::jsonb, '[]'::jsonb, false)
        """,
        (
            uuid.uuid4(),
            env_a["tenant"],
            wa,
            uuid.UUID(p1["id"]),
            Jsonb({"N1": [OFF_CODE] * 6 + ["EV"]}),
            Jsonb(
                [
                    {
                        "assignment_id": str(uuid.uuid4()),
                        "staff": "N1",
                        "staff_id": n1["id"],
                        "date": d,
                        "slot": "primary",
                        "shift_code": "EV" if d == "2026-12-13" else OFF_CODE,
                        "segments": (
                            [{"start": "16:00", "end": "23:00", "day_offset": 0}]
                            if d == "2026-12-13"
                            else []
                        ),
                        "paid_minutes": 420 if d == "2026-12-13" else 0,
                        "service_scope": {"level": "ward", "id": str(wa)},
                        "source": "manual",
                    }
                    for d in WEEK1_DATES
                ]
            ),
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (uuid.UUID(p1["id"]),),
    )
    # Mutate live EV to day (is_night=False)
    r_flip_a = ha.patch(
        f"/wards/{wa}/shift-types/{ev_created['id']}",
        {"expected_version": ev_created["version"], "is_night": False, "tags": ["day"]},
    )
    assert r_flip_a.status_code == 200, r_flip_a.text

    db = Database(app_dsn)
    db.open()
    try:
        with db.tx(
            env_a["tenant"], read_ward_ids=[wa], write_ward_ids=[wa], actor_role="head_nurse"
        ) as conn:
            audit_rows = conn.execute(
                "SELECT shift_code, night_status FROM published_external_night_audit"
                "(%s, '2026-12-01', '2026-12-31')",
                (wa,),
            ).fetchall()
            assert len(audit_rows) == 1, audit_rows
            assert audit_rows[0]["shift_code"] == "EV"
            assert audit_rows[0]["night_status"] == "unknown", audit_rows
            proven_rows = conn.execute(
                "SELECT * FROM published_external_night_assignments"
                "(%s, '2026-12-01', '2026-12-31')",
                (wa,),
            ).fetchall()
            assert proven_rows == [], proven_rows
    finally:
        db.close()

    r_val_a = ha.post(
        f"/wards/{wa}/periods/{p2['id']}/rosters/validate",
        {"base_version": 0, "cells": {"N1": [OFF_CODE, OFF_CODE, "N"] + [OFF_CODE] * 4}},
    )
    assert r_val_a.status_code == 200, r_val_a.text
    assert HISTORICAL_NIGHT_UNVERIFIED_RULE_ID in {
        v["rule_id"] for v in r_val_a.json()["violations"]
    }, r_val_a.json()

    # (2) Direction B: input_id = NULL, legacy day shift A (08:00-16:00, no is_night) -> live A
    #     mutated to night (is_night=True) -> MUST stay 'unknown' (NOT proven 'true'!) and
    #     trigger HISTORICAL_NIGHT_STATUS_UNVERIFIED!
    env_b = _setup_org(owner, client, "r5a-p03-null-input-d2n")
    wa_b, ha_b, nd_b = env_b["wa"], env_b["ha"], env_b["nd"]
    a_created = _add_shift(ha_b, wa_b, A)
    _add_shift(ha_b, wa_b, N)
    _add_shift(ha_b, wa_b, OFF)
    _set_gov(nd_b, wa_b, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=2)
    nb1 = _add_staff(ha_b, wa_b, "NB1", "E-P03B-1", "护B1")
    pb1 = _add_period(ha_b, wa_b, "2026-12-07", "2026-12-13")
    pb2 = _add_period(ha_b, wa_b, "2026-12-14", "2026-12-20")

    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, input_id, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'manual', NULL, %s, %s, 0, 1, 0, 0, true,
             '{}'::jsonb, '[]'::jsonb, false)
        """,
        (
            uuid.uuid4(),
            env_b["tenant"],
            wa_b,
            uuid.UUID(pb1["id"]),
            Jsonb({"NB1": ["A"] + [OFF_CODE] * 6}),
            Jsonb(
                [
                    {
                        "assignment_id": str(uuid.uuid4()),
                        "staff": "NB1",
                        "staff_id": nb1["id"],
                        "date": d,
                        "slot": "primary",
                        "shift_code": "A" if d == "2026-12-07" else OFF_CODE,
                        "segments": (
                            [{"start": "08:00", "end": "16:00", "day_offset": 0}]
                            if d == "2026-12-07"
                            else []
                        ),
                        "paid_minutes": 480 if d == "2026-12-07" else 0,
                        "service_scope": {"level": "ward", "id": str(wa_b)},
                        "source": "manual",
                    }
                    for d in WEEK1_DATES
                ]
            ),
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (uuid.UUID(pb1["id"]),),
    )
    r_flip_b = ha_b.patch(
        f"/wards/{wa_b}/shift-types/{a_created['id']}",
        {"expected_version": a_created["version"], "is_night": True, "tags": ["night"]},
    )
    assert r_flip_b.status_code == 200, r_flip_b.text

    db_b = Database(app_dsn)
    db_b.open()
    try:
        with db_b.tx(
            env_b["tenant"], read_ward_ids=[wa_b], write_ward_ids=[wa_b], actor_role="head_nurse"
        ) as conn:
            audit_rows_b = conn.execute(
                "SELECT shift_code, night_status FROM published_external_night_audit"
                "(%s, '2026-12-01', '2026-12-31')",
                (wa_b,),
            ).fetchall()
            assert len(audit_rows_b) == 1, audit_rows_b
            assert audit_rows_b[0]["shift_code"] == "A"
            assert audit_rows_b[0]["night_status"] == "unknown", audit_rows_b
            proven_rows_b = conn.execute(
                "SELECT * FROM published_external_night_assignments"
                "(%s, '2026-12-01', '2026-12-31')",
                (wa_b,),
            ).fetchall()
            assert proven_rows_b == [], proven_rows_b
    finally:
        db_b.close()

    r_val_b = ha_b.post(
        f"/wards/{wa_b}/periods/{pb2['id']}/rosters/validate",
        {"base_version": 0, "cells": {"NB1": [OFF_CODE, OFF_CODE, "N"] + [OFF_CODE] * 4}},
    )
    assert r_val_b.status_code == 200, r_val_b.text
    assert HISTORICAL_NIGHT_UNVERIFIED_RULE_ID in {
        v["rule_id"] for v in r_val_b.json()["violations"]
    }, r_val_b.json()

    # (3) Shift code missing from non-NULL solve_input -> ALSO stays 'unknown', never live template!
    si_missing = uuid.uuid4()
    owner.execute(
        """
        INSERT INTO solve_input
            (id, tenant_id, ward_id, period_id, fingerprint, problem,
             rule_set_version, config_version, requests_version)
        VALUES (%s, %s, %s, %s, 'sha256:missing-code', %s, 0, 1, 0)
        """,
        (
            si_missing,
            env_a["tenant"],
            wa,
            uuid.UUID(p1["id"]),
            Jsonb(
                {
                    "schema_version": "nsched-problem/v1",
                    "horizon": {
                        "start": "2026-12-07",
                        "end": "2026-12-13",
                        "timezone": "Asia/Shanghai",
                    },
                    "shift_types": [
                        {"code": OFF_CODE, "state": "rest", "paid_minutes": 0, "tags": []}
                    ],
                    "staff": [{"id": "N1"}],
                    "rules": [],
                }
            ),
        ),
    )
    owner.execute(
        "UPDATE roster_version SET input_id = %s WHERE period_id = %s AND version = 1",
        (si_missing, uuid.UUID(p1["id"])),
    )
    db_c = Database(app_dsn)
    db_c.open()
    try:
        with db_c.tx(
            env_a["tenant"], read_ward_ids=[wa], write_ward_ids=[wa], actor_role="head_nurse"
        ) as conn:
            audit_rows_c = conn.execute(
                "SELECT shift_code, night_status FROM published_external_night_audit"
                "(%s, '2026-12-01', '2026-12-31')",
                (wa,),
            ).fetchall()
            assert len(audit_rows_c) == 1 and audit_rows_c[0]["night_status"] == "unknown", (
                audit_rows_c
            )
    finally:
        db_c.close()


# ---------------------------------------------------------------------------
# 4. [P0-4] Same-Week Modification on Published Period With In-Period Unknown Night
# ---------------------------------------------------------------------------


def test_r5a_p0_4_same_week_published_unverified_night_paired_acceptance(
    owner: psycopg.Connection, client: Any
) -> None:
    """P0-4 paired acceptance test on the SAME published week:
    - Nurse A (N1) has an unrecoverable legacy 16:00-23:00 EV shift (night_status='unknown')
      on 2026-12-07; live EV template is now day (is_night=False, 08:00-16:00).
    - (A) Swapping Nurse B (N2) and Nurse C (N3) in the SAME week -> SUCCEEDS (200 / published)!
    - (B) Assigning Nurse A (N1) an additional night shift N in the SAME week that would breach
      48h interval (Dec 9) OR monthly night cap=1 (Dec 11) -> /validate, /swaps, AND /publish
      MUST REJECT with HISTORICAL_NIGHT_STATUS_UNVERIFIED!"""
    env = _setup_org(owner, client, "r5a-p04-same-week-unverified")
    wa, ha, nd = env["wa"], env["ha"], env["nd"]

    ev_shift = {
        "code": "EV",
        "display_name": "小夜班",
        "color": "#722ed1",
        "state": "work",
        "is_night": True,
        "segments": [{"start": "16:00", "end": "23:00"}],
        "paid_minutes": 420,
        "tags": [],
    }
    ev_created = _add_shift(ha, wa, ev_shift)
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, N)
    _add_shift(ha, wa, OFF)
    _set_gov(nd, wa, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=2)

    n1 = _add_staff(ha, wa, "N1", "E-P04-1", "护A")
    n2 = _add_staff(ha, wa, "N2", "E-P04-2", "护B")
    n3 = _add_staff(ha, wa, "N3", "E-P04-3", "护C")
    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")

    # Published v1: N1 has unrecoverable legacy EV on 2026-12-07 (night_status='unknown')
    v1_cells = {
        "N1": ["EV"] + [OFF_CODE] * 6,
        "N2": ["A"] + [OFF_CODE] * 6,
        "N3": [OFF_CODE, "A"] + [OFF_CODE] * 5,
    }
    wa_scope = {"level": "ward", "id": str(wa)}
    v1_assigns = []
    for sc, sid, row in (
        ("N1", n1["id"], v1_cells["N1"]),
        ("N2", n2["id"], v1_cells["N2"]),
        ("N3", n3["id"], v1_cells["N3"]),
    ):
        for d, code in zip(WEEK1_DATES, row, strict=True):
            item: dict[str, Any] = {
                "assignment_id": str(uuid.uuid4()),
                "staff": sc,
                "staff_id": sid,
                "date": d,
                "slot": "primary",
                "shift_code": code,
                "shift_version": 1,
                "service_scope": wa_scope,
                "segments": (
                    [{"start": "16:00", "end": "23:00", "day_offset": 0}]
                    if code == "EV"
                    else (
                        [{"start": "08:00", "end": "16:00", "day_offset": 0}] if code == "A" else []
                    )
                ),
                "paid_minutes": 420 if code == "EV" else (480 if code == "A" else 0),
                "source": "manual",
            }
            if code == "EV":
                item["night_status"] = "unknown"
            else:
                item["is_night"] = False
            v1_assigns.append(item)

    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, input_id, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'manual', NULL, %s, %s, 0, 1, 0, 0, true,
             '{}'::jsonb, '[]'::jsonb, false)
        """,
        (
            uuid.uuid4(),
            env["tenant"],
            wa,
            uuid.UUID(p1["id"]),
            Jsonb(v1_cells),
            Jsonb(v1_assigns),
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (uuid.UUID(p1["id"]),),
    )

    # Mutate live EV to day shift (is_night=False, 08:00-16:00)
    r_flip = ha.patch(
        f"/wards/{wa}/shift-types/{ev_created['id']}",
        {
            "expected_version": ev_created["version"],
            "is_night": False,
            "tags": ["day"],
            "segments": [{"start": "08:00", "end": "16:00"}],
        },
    )
    assert r_flip.status_code == 200, r_flip.text

    # (A) Unrelated swap between Nurse B (N2) and Nurse C (N3) in the SAME published week -> 200!
    r_swap_ok = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/swaps",
        {"expected_version": 1, "date": "2026-12-07", "staff_a": "N2", "staff_b": "N3"},
    )
    assert r_swap_ok.status_code == 200, f"Unrelated swap MUST succeed: {r_swap_ok.text}"

    # Read v2 detail (now published_version=2)
    r_v2 = ha.get(f"/wards/{wa}/periods/{p1['id']}/rosters/2")
    assert r_v2.status_code == 200, r_v2.text
    v2_assigns = r_v2.json()["assignments"]

    # (B1) Same week: assign N1 night shift N on 2026-12-09 (47h after Dec 7 16:00-23:00 EV)
    cand_48h = [
        (
            {**a, "shift_code": "N", "is_night": True}
            if (a["staff"] == "N1" and a["date"] == "2026-12-09")
            else a
        )
        for a in v2_assigns
    ]
    r_val_48h = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/validate",
        {"base_version": 2, "assignments": cand_48h},
    )
    assert r_val_48h.status_code == 200, r_val_48h.text
    assert HISTORICAL_NIGHT_UNVERIFIED_RULE_ID in {
        v["rule_id"] for v in r_val_48h.json()["violations"]
    }, f"Same-week 48h breach with unknown shift MUST emit UNVERIFIED: {r_val_48h.json()}"

    # (B2) Same week: assign N1 night shift N on 2026-12-11 (>48h gap, breaches monthly cap=1!)
    cand_monthly = [
        (
            {**a, "shift_code": "N", "is_night": True}
            if (a["staff"] == "N1" and a["date"] == "2026-12-11")
            else a
        )
        for a in v2_assigns
    ]
    r_val_m = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/validate",
        {"base_version": 2, "assignments": cand_monthly},
    )
    assert r_val_m.status_code == 200, r_val_m.text
    assert HISTORICAL_NIGHT_UNVERIFIED_RULE_ID in {
        v["rule_id"] for v in r_val_m.json()["violations"]
    }, f"Same-week monthly cap breach with unknown shift MUST emit UNVERIFIED: {r_val_m.json()}"

    # Save candidate as v3 (with unlock_reason) and attempt /publish -> MUST reject 422!
    r_save_v3 = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters",
        {
            "expected_version": 2,
            "assignments": cand_48h,
            "unlock_reason": "测试同周加夜班",
        },
    )
    assert r_save_v3.status_code == 201, r_save_v3.text
    assert r_save_v3.json()["hard_violations"] >= 1, r_save_v3.json()
    assert r_save_v3.json()["publishable"] is False, r_save_v3.json()

    r_pub_v3 = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/publish",
        {"expected_version": 3, "version": 3},
    )
    assert_problem(r_pub_v3, 422, "PUBLISH_BLOCKED")
    assert any(
        e.get("rule_id") == HISTORICAL_NIGHT_UNVERIFIED_RULE_ID
        for e in (r_pub_v3.json().get("errors") or [])
    ), r_pub_v3.json()


# ---------------------------------------------------------------------------
# 5. [P1-7] Custom Rule Matching Legacy Seasonal Pattern Never Skipped on New Snapshot
# ---------------------------------------------------------------------------


def test_r5a_p1_7_custom_rule_matching_legacy_seasonal_pattern_not_skipped(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """P1-7: User creates a custom hard rule matching old `season-0-N` ID + Chinese seasonal label
    + T03 deny params -> on a NEW cross-season snapshot, it MUST be expanded across the season
    switch (NOT skipped!) in solve, save, and /validate."""
    env = _setup_org(owner, client, "r5a-p17-legacy-season-custom")
    wa, ha = env["wa"], env["ha"]

    seasonal_n = {
        "code": "N",
        "display_name": "季节夜班",
        "color": "#722ed1",
        "state": "work",
        "is_night": True,
        "segments": [{"start": "22:00", "end": "08:00"}],
        "summer_segments": [{"start": "21:00", "end": "07:00"}],
        "winter_summer_schedule": {
            "enabled": True,
            "summer_start_mmdd": "05-01",
            "summer_end_mmdd": "09-30",
        },
        "paid_minutes": 600,
        "tags": ["night"],
    }
    _add_shift(ha, wa, seasonal_n)
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, OFF)
    _add_staff(ha, wa, "N1", "E-P17-1", "护1")

    # Custom user rule matching the EXACT legacy seasonal pattern (season-0-N + 季节时段切换（N）)
    _set_rules(
        ha,
        wa,
        [
            {
                "id": "season-0-N",
                "template": "T03",
                "priority": "hard",
                "business_label": "季节时段切换（N）",
                "params": {
                    "staff": {},
                    "shifts": {"codes": ["N"]},
                    "mode": "deny",
                    "ranges": [{"start": "2026-05-01", "end": "2026-05-03"}],
                },
            },
            # Softly prefer N every day so solver WOULD assign N on May 1-3 if rule were skipped!
            {
                "id": "prefer-n",
                "template": "T11",
                "priority": "high",
                "business_label": "倾向夜班",
                "params": {
                    "staff": {"ids": ["N1"]},
                    "dates": {"range": {"start": "2026-04-27", "end": "2026-05-03"}},
                    "shifts": {"codes": ["N"]},
                    "kind": "prefer",
                },
            },
        ],
    )

    p = _add_period(ha, wa, "2026-04-27", "2026-05-03")

    # (1) Snapshot MUST expand custom `season-0-N` to include summer variant `N.1`!
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx(
            env["tenant"], read_ward_ids=[wa], write_ward_ids=[wa], actor_role="head_nurse"
        ) as conn:
            prow = conn.execute(
                "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p["id"]),)
            ).fetchone()
            assert prow is not None
            snap = build_single_snapshot(conn, wa, prow)
            custom_rule = next(r for r in snap.problem["rules"] if r["id"] == "season-0-N")
            codes = set(custom_rule["params"]["shifts"]["codes"])
            assert "N" in codes and len(codes) >= 2, (
                f"Custom rule `season-0-N` MUST be expanded to summer variant: {custom_rule}"
            )
    finally:
        db.close()

    # (2) Solve MUST honor custom `season-0-N` and NEVER schedule N on 2026-05-01..03!
    r_job = ha.post(f"/wards/{wa}/periods/{p['id']}/solve-jobs", {"time_limit_s": 5})
    assert r_job.status_code == 202, r_job.text
    _run_worker_once(app_dsn)
    r_v1 = ha.get(f"/wards/{wa}/periods/{p['id']}/rosters/1")
    assert r_v1.status_code == 200, r_v1.text
    v1_n1 = r_v1.json()["cells"]["N1"]
    assert all(v1_n1[i] != "N" for i in (4, 5, 6)), (
        f"Solver skipped custom season-0-N rule on summer dates: {v1_n1}"
    )

    # (3) /validate AND manual save MUST flag N on summer date 2026-05-01 with rule_id='season-0-N'
    bad_cells = {"N1": [OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, "N", OFF_CODE, OFF_CODE]}
    r_val = ha.post(
        f"/wards/{wa}/periods/{p['id']}/rosters/validate",
        {"base_version": 1, "cells": bad_cells},
    )
    assert r_val.status_code == 200, r_val.text
    assert "season-0-N" in {v["rule_id"] for v in r_val.json()["violations"]}, r_val.json()

    r_save = ha.post(
        f"/wards/{wa}/periods/{p['id']}/rosters",
        {"expected_version": 1, "cells": bad_cells},
    )
    assert r_save.status_code == 201, r_save.text
    assert r_save.json()["hard_violations"] >= 1, r_save.json()


# ---------------------------------------------------------------------------
# 6. [P1-3] Legacy cells-Only Round-Trip Never Strips service_ward_id or night_status
# ---------------------------------------------------------------------------


def test_r5a_p1_3_legacy_cells_roundtrip_never_strips_service_ward_or_night_status(
    owner: psycopg.Connection, client: Any
) -> None:
    """P1-3: Legacy `cells`-only POST /rosters against:
    (a) Home ward unpublished joint draft with primary float-out service_scope (wb != wa),
    (b) Host ward unpublished joint draft with primary external support (is_external_support=True),
    (c) Version containing `night_status='unknown'`
    MUST reject with 409 LEGACY_CELLS_WRITE_LOSSY and create NO new version!"""
    env = _setup_org(owner, client, "r5a-p13-legacy-cells-lossy")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh = env["ha"], env["hb"], env["dh"]

    night_22 = {
        "code": "N",
        "display_name": "大夜班",
        "color": "#722ed1",
        "state": "work",
        "is_night": True,
        "segments": [{"start": "22:00", "end": "08:00"}],
        "paid_minutes": 600,
        "tags": ["night"],
    }
    for w_api, wid in ((ha, wa), (hb, wb)):
        _add_shift(w_api, wid, A)
        _add_shift(w_api, wid, night_22)
        _add_shift(w_api, wid, OFF)

    na1 = _add_staff(ha, wa, "NA1", "E-P13-NA1", "护A1")
    b1 = _add_staff(hb, wb, "B1", "E-P13-B1", "护B1")
    _grant_support(dh, dept, na1["id"], wa, wb)

    p_wa = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    p_wb = _add_period(hb, wb, "2026-12-07", "2026-12-13")
    p_unv = _add_period(ha, wa, "2026-12-14", "2026-12-20")

    # (a) Home ward unpublished joint draft with primary float-out to wb on 2026-12-07
    wa_cells = {"NA1": ["A"] + [OFF_CODE] * 6}
    wa_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "NA1",
            "staff_id": na1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": "A" if d == "2026-12-07" else OFF_CODE,
            "is_night": False,
            "segments": (
                [{"start": "08:00", "end": "16:00", "day_offset": 0}] if d == "2026-12-07" else []
            ),
            "paid_minutes": 480 if d == "2026-12-07" else 0,
            "service_scope": {"level": "ward", "id": str(wb if d == "2026-12-07" else wa)},
            "source": "joint_solve",
        }
        for d in WEEK1_DATES
    ]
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
            wa,
            uuid.UUID(p_wa["id"]),
            Jsonb(wa_cells),
            Jsonb(wa_assigns),
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1 WHERE id = %s", (uuid.UUID(p_wa["id"]),)
    )

    r_home = ha.post(
        f"/wards/{wa}/periods/{p_wa['id']}/rosters",
        {"expected_version": 1, "cells": wa_cells},
    )
    assert_problem(r_home, 409, "LEGACY_CELLS_WRITE_LOSSY")
    assert owner.execute(
        "SELECT count(*) FROM roster_version WHERE period_id = %s", (uuid.UUID(p_wa["id"]),)
    ).fetchone() == (1,)

    # (b) Host ward unpublished joint draft with primary external support from wa on 2026-12-07
    wb_cells = {"B1": [OFF_CODE] * 7}
    wb_assigns = [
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
        for d in WEEK1_DATES
    ] + [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "NA1",
            "staff_id": na1["id"],
            "home_ward_id": str(wa),
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "A",
            "is_night": False,
            "is_external_support": True,
            "segments": [{"start": "08:00", "end": "16:00", "day_offset": 0}],
            "paid_minutes": 480,
            "service_scope": {"level": "ward", "id": str(wb)},
            "source": "joint_solve",
        }
    ]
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
            wb,
            uuid.UUID(p_wb["id"]),
            Jsonb(wb_cells),
            Jsonb(wb_assigns),
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1 WHERE id = %s", (uuid.UUID(p_wb["id"]),)
    )

    r_host = hb.post(
        f"/wards/{wb}/periods/{p_wb['id']}/rosters",
        {"expected_version": 1, "cells": wb_cells},
    )
    assert_problem(r_host, 409, "LEGACY_CELLS_WRITE_LOSSY")
    assert owner.execute(
        "SELECT count(*) FROM roster_version WHERE period_id = %s", (uuid.UUID(p_wb["id"]),)
    ).fetchone() == (1,)

    # (c) Version containing `night_status='unknown'`
    unv_cells = {"NA1": ["A"] + [OFF_CODE] * 6}
    unv_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "NA1",
            "staff_id": na1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": "A" if d == "2026-12-14" else OFF_CODE,
            **({"night_status": "unknown"} if d == "2026-12-14" else {"is_night": False}),
            "segments": (
                [{"start": "16:00", "end": "23:00", "day_offset": 0}] if d == "2026-12-14" else []
            ),
            "paid_minutes": 420 if d == "2026-12-14" else 0,
            "service_scope": {"level": "ward", "id": str(wa)},
            "source": "manual",
        }
        for d in WEEK2_DATES
    ]
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'manual', %s, %s, 0, 1, 0, 0, true,
             '{}'::jsonb, '[]'::jsonb, false)
        """,
        (
            uuid.uuid4(),
            env["tenant"],
            wa,
            uuid.UUID(p_unv["id"]),
            Jsonb(unv_cells),
            Jsonb(unv_assigns),
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1 WHERE id = %s", (uuid.UUID(p_unv["id"]),)
    )

    r_unv = ha.post(
        f"/wards/{wa}/periods/{p_unv['id']}/rosters",
        {"expected_version": 1, "cells": unv_cells},
    )
    assert_problem(r_unv, 409, "LEGACY_CELLS_WRITE_LOSSY")
    assert owner.execute(
        "SELECT count(*) FROM roster_version WHERE period_id = %s", (uuid.UUID(p_unv["id"]),)
    ).fetchone() == (1,)


# ---------------------------------------------------------------------------
# 7. [P2-1] /validate Request Model Accepts `night_status` From Version Detail
# ---------------------------------------------------------------------------


def test_r5a_p2_1_validate_accepts_night_status_from_version_detail(
    owner: psycopg.Connection, client: Any
) -> None:
    """P2-1: GET version detail returns `night_status` on assignments -> posting those exact
    assignments verbatim to POST /validate MUST return 200 (NOT 422), and client spoofing
    `night_status='false'` MUST NOT downgrade server-frozen `unknown`."""
    env = _setup_org(owner, client, "r5a-p21-validate-night-status")
    wa, ha, nd = env["wa"], env["ha"], env["nd"]
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, N)
    _add_shift(ha, wa, OFF)
    _set_gov(nd, wa, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=2)
    n1 = _add_staff(ha, wa, "N1", "E-P21-1", "护1")
    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")

    v1_cells = {"N1": ["A"] + [OFF_CODE] * 6}
    v1_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "N1",
            "staff_id": n1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": "A" if d == "2026-12-07" else OFF_CODE,
            **({"night_status": "unknown"} if d == "2026-12-07" else {"is_night": False}),
            "segments": (
                [{"start": "16:00", "end": "23:00", "day_offset": 0}] if d == "2026-12-07" else []
            ),
            "paid_minutes": 420 if d == "2026-12-07" else 0,
            "service_scope": {"level": "ward", "id": str(wa)},
            "source": "manual",
        }
        for d in WEEK1_DATES
    ]
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'manual', %s, %s, 0, 1, 0, 0, true,
             '{}'::jsonb, '[]'::jsonb, false)
        """,
        (uuid.uuid4(), env["tenant"], wa, uuid.UUID(p1["id"]), Jsonb(v1_cells), Jsonb(v1_assigns)),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (uuid.UUID(p1["id"]),),
    )

    r_get = ha.get(f"/wards/{wa}/periods/{p1['id']}/rosters/1")
    assert r_get.status_code == 200, r_get.text
    detail_assigns = r_get.json()["assignments"]
    assert any(a.get("night_status") == "unknown" for a in detail_assigns), detail_assigns

    # Verbatim round-trip to POST /validate -> 200 (NOT 422!)
    r_val = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/validate",
        {"base_version": 1, "assignments": detail_assigns},
    )
    assert r_val.status_code == 200, f"Expected 200 (not 422) on verbatim detail: {r_val.text}"
    assert r_val.json()["hard_violations"] == 0, r_val.json()

    # Spoof attempt: client sends night_status="false" + is_night=False on Dec 7 AND adds N on Dec 9
    spoofed = []
    for a in detail_assigns:
        if a["date"] == "2026-12-07":
            spoofed.append({**a, "night_status": "false", "is_night": False})
        elif a["date"] == "2026-12-09":
            spoofed.append({**a, "shift_code": "N", "is_night": True})
        else:
            spoofed.append(a)
    r_spoof = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/validate",
        {"base_version": 1, "assignments": spoofed},
    )
    assert r_spoof.status_code == 200, r_spoof.text
    assert HISTORICAL_NIGHT_UNVERIFIED_RULE_ID in {
        v["rule_id"] for v in r_spoof.json()["violations"]
    }, f"Client spoofing night_status='false' MUST NOT bypass server unknown: {r_spoof.json()}"


# ---------------------------------------------------------------------------
# 7b. [R5 Audit Fix 1 & Fix 4] Legacy assignments IS NULL, Pre-R4 Missing-Flag
#     Normalization, and Non-Seasonal Legacy-Signature Alias Expansion
# ---------------------------------------------------------------------------


def test_r5a_fix1_legacy_assignments_null_get_version_and_parent_preservation(
    owner: psycopg.Connection, client: Any
) -> None:
    """Fix 1a/1b: Legacy `assignments IS NULL` version with valid `solve_input` MUST:
    1) Return exact frozen `is_night` (`False` for OFF/A, `True` for N/frozen-night EV,
       NEVER `night_status='unknown'`) from GET /rosters/{v}.
    2) Populate `unchanged_parent_map` accurately in POST /validate and POST /rosters
       (save_manual_version) so unchanged cells keep frozen `is_night=True` even after
       the live shift template is mutated to a day shift."""
    env = _setup_org(owner, client, "r5a-fix1-legacy-null")
    wa, ha, nd = env["wa"], env["ha"], env["nd"]
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, N)
    _add_shift(ha, wa, OFF)
    ev = _add_shift(
        ha,
        wa,
        {
            "code": "EV",
            "display_name": "小夜班",
            "color": "#fa8c16",
            "state": "work",
            "is_night": True,
            "segments": [{"start": "16:00", "end": "23:00"}],
            "paid_minutes": 420,
            "tags": ["night"],
        },
    )
    _set_gov(nd, wa, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=2)
    n1 = _add_staff(ha, wa, "N1", "E-FIX1-1", "护1")
    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")

    # Seed a valid frozen solve_input (EV is night=True in snapshot) + legacy assignments IS NULL
    si_id = uuid.uuid4()
    frozen_problem = {
        "horizon": {"start": "2026-12-07", "days": 7},
        "shift_types": [
            {
                "code": OFF_CODE,
                "display_name": "休",
                "state": "rest",
                "segments": [],
                "paid_minutes": 0,
                "tags": ["rest"],
                "is_night": False,
            },
            {
                "code": "A",
                "display_name": "白班",
                "state": "work",
                "segments": [{"start": "08:00", "end": "16:00"}],
                "paid_minutes": 480,
                "tags": ["day"],
                "is_night": False,
            },
            {
                "code": "N",
                "display_name": "夜班",
                "state": "work",
                "segments": [{"start": "22:00", "end": "08:00"}],
                "paid_minutes": 600,
                "tags": ["night"],
                "is_night": True,
            },
            {
                "code": "EV",
                "display_name": "小夜班",
                "state": "work",
                "segments": [{"start": "16:00", "end": "23:00"}],
                "paid_minutes": 420,
                "tags": ["night"],
                "is_night": True,
            },
        ],
        "staff": [{"id": "N1", "labels": ["N2"], "pools": ["rotating"]}],
        "rules": [],
    }
    owner.execute(
        """
        INSERT INTO solve_input
            (id, tenant_id, ward_id, period_id, fingerprint, problem,
             rule_set_version, config_version, requests_version)
        VALUES (%s, %s, %s, %s, 'sha256:r5a-fix1-legacy-null', %s, 0, 1, 0)
        """,
        (si_id, env["tenant"], wa, uuid.UUID(p1["id"]), Jsonb(frozen_problem)),
    )
    v1_cells = {"N1": ["EV", "A", OFF_CODE, "N", OFF_CODE, OFF_CODE, OFF_CODE]}
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, input_id, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'solve', %s, %s, NULL, 0, 1, 0, 0, true,
             '{}'::jsonb, '[]'::jsonb, false)
        """,
        (uuid.uuid4(), env["tenant"], wa, uuid.UUID(p1["id"]), si_id, Jsonb(v1_cells)),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (uuid.UUID(p1["id"]),),
    )

    # Mutate live EV template from night -> day (is_night=False, 08:00-16:00)
    r_flip = ha.patch(
        f"/wards/{wa}/shift-types/{ev['id']}",
        {
            "expected_version": ev["version"],
            "is_night": False,
            "tags": ["day"],
            "segments": [{"start": "08:00", "end": "16:00"}],
        },
    )
    assert r_flip.status_code == 200, r_flip.text

    # (1) GET /rosters/1 must classify OFF/A -> is_night=False, N/EV -> is_night=True (NOT unknown)
    r_get = ha.get(f"/wards/{wa}/periods/{p1['id']}/rosters/1")
    assert r_get.status_code == 200, r_get.text
    by_date = {a["date"]: a for a in r_get.json()["assignments"]}
    assert by_date["2026-12-07"].get("is_night") is True, by_date["2026-12-07"]
    assert by_date["2026-12-07"].get("night_status") != "unknown"
    assert by_date["2026-12-08"].get("is_night") is False, by_date["2026-12-08"]
    assert by_date["2026-12-08"].get("night_status") != "unknown"
    assert by_date["2026-12-09"].get("is_night") is False, by_date["2026-12-09"]
    assert by_date["2026-12-09"].get("night_status") != "unknown"
    assert by_date["2026-12-10"].get("is_night") is True, by_date["2026-12-10"]
    assert by_date["2026-12-10"].get("night_status") != "unknown"

    # (2) POST /validate keeping EV on Dec 7 unchanged + N on Dec 10 (monthly_night_max=1):
    #     must preserve frozen EV is_night=True from legacy assignments IS NULL parent!
    cand_assigns = [
        {
            "staff": "N1",
            "staff_id": n1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": code,
        }
        for d, code in zip(WEEK1_DATES, v1_cells["N1"], strict=True)
    ]
    r_val = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/validate",
        {"base_version": 1, "assignments": cand_assigns},
    )
    assert r_val.status_code == 200, r_val.text
    val_rules = {v["rule_id"] for v in r_val.json()["violations"]}
    assert "gov-monthly-night-max" in val_rules, (
        f"Legacy assignments IS NULL parent lost frozen EV is_night=True: {r_val.json()}"
    )

    # (3) POST /rosters keeping EV on Dec 7 unchanged while changing Dec 8 A->OFF
    #     must preserve frozen EV is_night=True (not live EV is_night=False)!
    cand_save = [
        {**a, "shift_code": OFF_CODE} if a["date"] == "2026-12-08" else a for a in cand_assigns
    ]
    r_save = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters",
        {
            "expected_version": 1,
            "assignments": cand_save,
            "unlock_reason": "测试legacy父版本冻结保留",
        },
    )
    assert r_save.status_code == 201, r_save.text
    assert r_save.json()["hard_violations"] >= 1, r_save.json()
    r_v2 = ha.get(f"/wards/{wa}/periods/{p1['id']}/rosters/2")
    assert r_v2.status_code == 200, r_v2.text
    v2_ev = next(a for a in r_v2.json()["assignments"] if a["date"] == "2026-12-07")
    assert v2_ev.get("is_night") is True, (
        f"save_manual_version dropped frozen EV is_night=True from legacy NULL parent: {v2_ev}"
    )


def test_r5a_fix1_pre_r4_missing_flag_assignments_validate_and_quality(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """Fix 1c: Pre-R4 published `assignments` row lacking BOTH `is_night` and `night_status`
    (legacy 16:00-23:00 EV shift, input_id IS NULL) MUST trigger HISTORICAL_NIGHT_STATUS_UNVERIFIED
    on BOTH POST /validate (cells-only and assignments) AND GET /rosters/{v}/quality when the
    nurse has an additional conflicting night shift."""
    env = _setup_org(owner, client, "r5a-fix1-prer4-flags")
    wa, ha, nd = env["wa"], env["ha"], env["nd"]
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, N)
    _add_shift(ha, wa, OFF)
    ev = _add_shift(
        ha,
        wa,
        {
            "code": "EV",
            "display_name": "小夜班",
            "color": "#fa8c16",
            "state": "work",
            "is_night": False,
            "segments": [{"start": "08:00", "end": "16:00"}],
            "paid_minutes": 480,
            "tags": ["day"],
        },
    )
    assert ev["id"]
    _set_gov(nd, wa, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=2)
    n1 = _add_staff(ha, wa, "N1", "E-PRER4-1", "护1")
    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")

    wa_scope = {"level": "ward", "id": str(wa)}
    # v1 (published): pre-R4 assignments missing BOTH `is_night` and `night_status`
    v1_cells = {"N1": ["EV"] + [OFF_CODE] * 6}
    v1_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "N1",
            "staff_id": n1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": "EV" if d == "2026-12-07" else OFF_CODE,
            "segments": (
                [{"start": "16:00", "end": "23:00", "day_offset": 0}] if d == "2026-12-07" else []
            ),
            "paid_minutes": 420 if d == "2026-12-07" else 0,
            "service_scope": wa_scope,
            "source": "manual",
        }
        for d in WEEK1_DATES
    ]
    # v2: same pre-R4 missing-flag EV on Dec 7 PLUS night shift N on Dec 9
    v2_cells = {"N1": ["EV", OFF_CODE, "N"] + [OFF_CODE] * 4}
    v2_assigns = [
        (
            {
                "assignment_id": str(uuid.uuid4()),
                "staff": "N1",
                "staff_id": n1["id"],
                "date": "2026-12-09",
                "slot": "primary",
                "shift_code": "N",
                "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
                "paid_minutes": 600,
                "service_scope": wa_scope,
                "source": "manual",
            }
            if a["date"] == "2026-12-09"
            else dict(a)
        )
        for a in v1_assigns
    ]
    # Build authentic pre-R4 solve_input for v2 via build_single_snapshot, then strip is_night/tags
    # from EV (16:00-23:00) so EV is genuinely ambiguous pre-R4 evidence while real night governance
    # rules remain intact for GET /rosters/2/quality.
    si_v2_id = uuid.uuid4()
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx(
            env["tenant"], read_ward_ids=[wa], write_ward_ids=[wa], actor_role="head_nurse"
        ) as c:
            prow = c.execute(
                "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p1["id"]),)
            ).fetchone()
            assert prow is not None
            snap_v2 = build_single_snapshot(c, wa, dict(prow))
    finally:
        db.close()
    pre_r4_problem = dict(snap_v2.problem)
    pre_r4_shifts = []
    for st in pre_r4_problem["shift_types"]:
        st_copy = dict(st)
        if st_copy.get("code") == "EV":
            st_copy.pop("is_night", None)
            st_copy["tags"] = []
            st_copy["segments"] = [{"start": "16:00", "end": "23:00"}]
            st_copy["paid_minutes"] = 420
        pre_r4_shifts.append(st_copy)
    pre_r4_problem["shift_types"] = pre_r4_shifts
    owner.execute(
        """
        INSERT INTO solve_input
            (id, tenant_id, ward_id, period_id, fingerprint, problem,
             rule_set_version, config_version, requests_version)
        VALUES (%s, %s, %s, %s, 'sha256:r5a-fix1-prer4-v2', %s, 0, 1, 0)
        """,
        (si_v2_id, env["tenant"], wa, uuid.UUID(p1["id"]), Jsonb(pre_r4_problem)),
    )
    for ver, inp_id, cells_val, assigns_val in (
        (1, None, v1_cells, v1_assigns),
        (2, si_v2_id, v2_cells, v2_assigns),
    ):
        owner.execute(
            """
            INSERT INTO roster_version
                (id, tenant_id, ward_id, period_id, version, source, input_id, cells, assignments,
                 rule_set_version, config_version, requests_version,
                 hard_violations, publishable, cell_sources, locks, has_multi_assignments)
            VALUES
                (%s, %s, %s, %s, %s, 'manual', %s, %s, %s, 0, 1, 0, 0, true,
                 '{}'::jsonb, '[]'::jsonb, false)
            """,
            (
                uuid.uuid4(),
                env["tenant"],
                wa,
                uuid.UUID(p1["id"]),
                ver,
                inp_id,
                Jsonb(cells_val),
                Jsonb(assigns_val),
            ),
        )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 2, published_version = 1 WHERE id = %s",
        (uuid.UUID(p1["id"]),),
    )

    # (1) POST /validate (cells-only path, cells != v1_cells adding N on Dec 9)
    r_val_cells = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/validate",
        {"base_version": 1, "cells": v2_cells},
    )
    assert r_val_cells.status_code == 200, r_val_cells.text
    assert HISTORICAL_NIGHT_UNVERIFIED_RULE_ID in {
        v["rule_id"] for v in r_val_cells.json()["violations"]
    }, f"/validate cells-only skipped pre-R4 missing-flag EV: {r_val_cells.json()}"

    # (2) POST /validate (cells-only path, cells == v2_cells)
    r_val_same = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/validate",
        {"base_version": 2, "cells": v2_cells},
    )
    assert r_val_same.status_code == 200, r_val_same.text
    assert HISTORICAL_NIGHT_UNVERIFIED_RULE_ID in {
        v["rule_id"] for v in r_val_same.json()["violations"]
    }, f"/validate same-cells skipped pre-R4 missing-flag EV: {r_val_same.json()}"

    # (3) GET /rosters/2/quality MUST also emit HISTORICAL_NIGHT_STATUS_UNVERIFIED!
    r_qual = ha.get(f"/wards/{wa}/periods/{p1['id']}/rosters/2/quality")
    assert r_qual.status_code == 200, r_qual.text
    q_body = r_qual.json()
    assert q_body["hard_violations"] >= 1, q_body
    assert HISTORICAL_NIGHT_UNVERIFIED_RULE_ID in {
        r["rule_id"] for r in q_body["rules"] if not r["satisfied"]
    }, f"/quality skipped pre-R4 missing-flag EV: {q_body}"


def test_r5a_fix4_non_seasonal_ward_custom_legacy_signature_rule_not_skipped_on_frozen_alias(
    owner: psycopg.Connection, client: Any
) -> None:
    """Fix 4 [P2]: Non-seasonal ward (no seasonal shifts -> has_modern_seasonal=False) has a
    custom hard rule matching old `season-0-N` + `季节时段切换（N）` + T03 deny signature, AND a
    frozen shift alias (`fz1.N`) because live `N` segments changed -> alias remapping MUST NOT
    skip expanding the custom rule!"""
    env = _setup_org(owner, client, "r5a-fix4-nonseasonal-alias")
    wa, ha = env["wa"], env["ha"]
    _add_shift(ha, wa, A)
    n_shift = _add_shift(
        ha,
        wa,
        {
            "code": "N",
            "display_name": "大夜班",
            "color": "#722ed1",
            "state": "work",
            "is_night": True,
            "segments": [{"start": "22:00", "end": "08:00"}],
            "paid_minutes": 600,
            "tags": ["night"],
        },
    )
    _add_shift(ha, wa, OFF)
    n1 = _add_staff(ha, wa, "N1", "E-FIX4-1", "护1")
    _set_rules(
        ha,
        wa,
        [
            {
                "id": "season-0-N",
                "template": "T03",
                "priority": "hard",
                "business_label": "季节时段切换（N）",
                "params": {
                    "staff": {},
                    "shifts": {"codes": ["N"]},
                    "mode": "deny",
                    "ranges": [{"start": "2026-12-08", "end": "2026-12-08"}],
                },
            }
        ],
    )
    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")

    # Seed published v1 where N1 works N on Dec 8 with frozen segments 22:00-08:00
    wa_scope = {"level": "ward", "id": str(wa)}
    v1_cells = {"N1": [OFF_CODE, "N"] + [OFF_CODE] * 5}
    v1_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "N1",
            "staff_id": n1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": "N" if d == "2026-12-08" else OFF_CODE,
            "is_night": d == "2026-12-08",
            "segments": (
                [{"start": "22:00", "end": "08:00", "day_offset": 0}] if d == "2026-12-08" else []
            ),
            "paid_minutes": 600 if d == "2026-12-08" else 0,
            "service_scope": wa_scope,
            "source": "manual",
        }
        for d in WEEK1_DATES
    ]
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, input_id, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'manual', NULL, %s, %s, 1, 1, 0, 0, true,
             '{}'::jsonb, '[]'::jsonb, false)
        """,
        (uuid.uuid4(), env["tenant"], wa, uuid.UUID(p1["id"]), Jsonb(v1_cells), Jsonb(v1_assigns)),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (uuid.UUID(p1["id"]),),
    )

    # Mutate live N segments (22:00-08:00 -> 21:00-07:00) so /validate builds frozen alias fz1.N
    r_upd = ha.patch(
        f"/wards/{wa}/shift-types/{n_shift['id']}",
        {
            "expected_version": n_shift["version"],
            "segments": [{"start": "21:00", "end": "07:00"}],
        },
    )
    assert r_upd.status_code == 200, r_upd.text

    # /validate MUST expand custom `season-0-N` to include `fz1.N` and flag the Dec 8 violation!
    r_val = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/validate",
        {"base_version": 1, "assignments": v1_assigns},
    )
    assert r_val.status_code == 200, r_val.text
    viol_ids = {v["rule_id"] for v in r_val.json()["violations"]}
    assert "season-0-N" in viol_ids, (
        f"Custom legacy-signature rule skipped on non-seasonal ward: {r_val.json()}"
    )


# ---------------------------------------------------------------------------
# 8. Migration 0029 Upgrade/Downgrade & Fail-Closed RLS/ACL Audit
# ---------------------------------------------------------------------------


def test_r5a_0029_migration_roundtrip_and_rls_fail_closed(cluster: LocalCluster) -> None:
    """Verify 0028 -> 0029 -> 0028 -> 0029 clean round-trip, SECURITY DEFINER + search_path,
    and fail-closed ACLs/RLS."""
    db_name = f"t_r5a_0029_{uuid.uuid4().hex[:8]}"
    cluster.create_database(db_name)
    owner_url = cluster.url(OWNER_ROLE, db_name)
    owner_dsn = cluster.dsn(OWNER_ROLE, db_name)
    app_dsn = cluster.dsn("nsched_app", db_name)

    migrate.upgrade(owner_url, "0028")
    migrate.upgrade(owner_url, "0029")
    with psycopg.connect(owner_dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0029",)
        for fn in (
            "published_external_night_audit",
            "published_support_staff_night_audit",
            "published_external_night_assignments",
        ):
            row = conn.execute(
                "SELECT prosecdef, proconfig FROM pg_proc WHERE proname = %s",
                (fn,),
            ).fetchone()
            assert row is not None, fn
            assert row[0] is True, f"{fn} must be SECURITY DEFINER"
            assert any("search_path=pg_catalog, public" in str(c) for c in (row[1] or ())), (
                fn,
                row[1],
            )
            priv = conn.execute(
                "SELECT has_function_privilege('public', oid, 'EXECUTE'), "
                "has_function_privilege('nsched_app', oid, 'EXECUTE') "
                "FROM pg_proc WHERE proname = %s",
                (fn,),
            ).fetchone()
            assert priv == (False, True), (fn, priv)

        # Seed input_id=NULL legacy shift to verify fail-closed behavior under empty GUC
        t_id = admin.create_tenant(conn, "R5A-0029隐私校验医院")
        campus = admin.create_site(conn, t_id, "C1", "本部")
        dept = admin.create_department(conn, t_id, "D1", "内科", campus)
        wa = admin.create_ward(conn, t_id, "WA", "病房A", [campus], department_id=dept)
        sa_id = uuid.uuid4()
        conn.execute(
            "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
            "VALUES (%s, %s, %s, 'NA1', 'EMP-0029', '护A1')",
            (sa_id, t_id, wa),
        )
        p_wa = uuid.uuid4()
        conn.execute(
            "INSERT INTO schedule_period "
            "(id, tenant_id, ward_id, start_date, end_date, roster_version, published_version) "
            "VALUES (%s, %s, %s, '2026-12-07', '2026-12-13', 1, 1)",
            (p_wa, t_id, wa),
        )
        conn.execute(
            """
            INSERT INTO roster_version
                (id, tenant_id, ward_id, period_id, version, source, input_id, cells, assignments,
                 rule_set_version, config_version, requests_version,
                 hard_violations, publishable, cell_sources, locks, has_multi_assignments)
            VALUES
                (%s, %s, %s, %s, 1, 'manual', NULL, '{"NA1":["EV"]}'::jsonb, %s, 0, 1, 0, 0, true,
                 '{}'::jsonb, '[]'::jsonb, false)
            """,
            (
                uuid.uuid4(),
                t_id,
                wa,
                p_wa,
                Jsonb(
                    [
                        {
                            "assignment_id": str(uuid.uuid4()),
                            "staff": "NA1",
                            "staff_id": str(sa_id),
                            "date": "2026-12-07",
                            "slot": "primary",
                            "shift_code": "EV",
                            "segments": [{"start": "16:00", "end": "23:00", "day_offset": 0}],
                            "paid_minutes": 420,
                            "service_scope": {"level": "ward", "id": str(wa)},
                            "source": "manual",
                        }
                    ]
                ),
            ),
        )

    db = Database(app_dsn)
    db.open()
    try:
        # Empty GUC -> 0 rows
        with db.tx() as conn:
            assert (
                conn.execute(
                    "SELECT * FROM published_external_night_audit(%s, '2026-12-01', '2026-12-31')",
                    (wa,),
                ).fetchall()
                == []
            )
        # Nurse role -> 0 rows
        with db.tx(t_id, read_ward_ids=[wa], actor_role="nurse") as conn:
            assert (
                conn.execute(
                    "SELECT * FROM published_external_night_audit(%s, '2026-12-01', '2026-12-31')",
                    (wa,),
                ).fetchall()
                == []
            )
        # Authorized head_nurse -> returns 1 'unknown' row (NOT fabricated false!)
        with db.tx(t_id, read_ward_ids=[wa], actor_role="head_nurse") as conn:
            rows = conn.execute(
                "SELECT shift_code, night_status FROM published_external_night_audit"
                "(%s, '2026-12-01', '2026-12-31')",
                (wa,),
            ).fetchall()
            assert len(rows) == 1 and rows[0]["night_status"] == "unknown", rows
    finally:
        db.close()

    # Clean downgrade 0029 -> 0028 and re-upgrade 0028 -> 0029
    command.downgrade(migrate.config(owner_url), "0028")
    with psycopg.connect(owner_dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0028",)
    migrate.upgrade(owner_url, "0029")
    with psycopg.connect(owner_dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0029",)
