"""Codex Round-4A Hard Rules & Scheduling Correctness Closure Tests.

Covers all API & DB items in Batch R4-A (engine T05 multi-slot parity P1-6 is covered in
engine/tests/check/test_t05_multislot_parity.py):
1. [P0-1] Day-only home ward regular nurse floating to Ward B enforces 48h night interval,
   monthly night cap, and consecutive night max in BOTH joint solve AND Ward-B / Ward-A
   re-validation & publish.
2. [P0-2] Custom user hard rules starting with `season-` (e.g. `season-night-ban`) are expanded
   across mid-week season switches identically to normal rule IDs across solve, save & validate.
3. [P0-3] 3-state historical night audit in migration 0028:
   (a) Legacy unrecoverable `16:00-23:00` shift fails closed with
       `HISTORICAL_NIGHT_STATUS_UNVERIFIED` ("历史夜班性质待核实") on next week's
       validation & publish (even after unrelated swap).
   (b) Flipping a live day shift template's `is_night=True` never retroactively reclassifies old
       published day shifts as night shifts.
4. [P1-5] Frozen primary shift aliases never mask fixed-lock conflicts when candidate shift differs
   from the locked shift (both local and cross-ward re-validation).
5. [P1-7] `/quality` parity with solver & `/validate` on standby oncall coverage, mid-week season
   switch, and non-counting interns.
6. [P2-1] Legacy `cells`-only client saving an unchanged mid-week cross-season roster succeeds
   instead of raising bogus 409 `LEGACY_CELLS_WRITE_LOSSY`.
7. Migration 0028 clean upgrade/downgrade (`0027 <-> 0028`) and fail-closed RLS/ACL checks.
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
from nsched_api.domain.joint_jobs import write_joint_result
from nsched_api.domain.joint_snapshot import build_joint_snapshot
from nsched_api.domain.quality import quality_report
from nsched_api.domain.rosters import cells_to_roster
from nsched_api.domain.snapshot import build as build_single_snapshot
from nsched_api.domain.workbench import (
    HISTORICAL_NIGHT_UNVERIFIED_LABEL,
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
    wa = admin.create_ward(owner, t, "WA", "日间病房A", [campus], department_id=dept)
    wb = admin.create_ward(owner, t, "WB", "住院病房B", [campus], department_id=dept)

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
    mentor_qualified: bool = False,
) -> dict[str, Any]:
    r = api.post(
        f"/wards/{ward_id}/staff",
        {
            "code": code,
            "employee_no": emp_no,
            "name": name,
            "labels": labels if labels is not None else ["N2"],
            "pools": ["rotating"],
            "mentor_qualified": mentor_qualified,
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
            "rules": [{"rule": rule, "meta": {"reason": "R4-A测试规则"}} for rule in rules],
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
# 1. [P0-1] Day-only home ward nurse floating to Ward B night governance rules
# ---------------------------------------------------------------------------


def test_r4a_p0_1_day_only_home_ward_floating_night_interval_and_monthly_cap(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """Ward A has ONLY day shift (A) + OFF; Ward B has A + night shift N (22:00-08:00) + OFF.
    An independently qualified regular nurse NA1 from Ward A floats to Ward B:
    - Case A: two night shifts < 48h apart -> BOTH joint solve AND Ward-B / Ward-A revalidation
      MUST REJECT!
    - Case B: NA1 already reached monthly_night_max=1 via a published historical night shift ->
      assigning another night shift in Ward B MUST be REJECTED by BOTH joint solve AND
      Ward-B revalidation/publish (even under Ward B head_nurse RLS scope [wb] only!)."""
    env = _setup_org(owner, client, "r4a-p01-dayonly-night")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]

    # Ward A: day-only (zero night shifts!)
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, OFF)
    # Ward B: day + night N + OFF
    _add_shift(hb, wb, A)
    _add_shift(hb, wb, N)
    _add_shift(hb, wb, OFF)

    _set_gov(
        nd,
        wb,
        night_interval_hours=48,
        monthly_night_max=1,
        consecutive_night_max=1,
    )

    na1 = _add_staff(ha, wa, "NA1", "E-R4A-NA1", "A区常规护士1")
    b1 = _add_staff(hb, wb, "B1", "E-R4A-B1", "B区常规护士1")
    _grant_support(dh, dept, na1["id"], wa, wb)

    p_wa_w1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    p_wb_w1 = _add_period(hb, wb, "2026-12-07", "2026-12-13")
    p_wa_w2 = _add_period(ha, wa, "2026-12-14", "2026-12-20")
    p_wb_w2 = _add_period(hb, wb, "2026-12-14", "2026-12-20")

    # ---- Case A: two night shifts < 48h apart (Dec 7 22:00-08:00 & Dec 9 22:00-08:00 -> 38h gap)
    # Require 2 nights on both Dec 7 and Dec 9 in Ward B (only NA1 + B1 exist -> NA1 must work!)
    _set_rules(
        hb,
        wb,
        [
            {
                "id": "wb-need-2n-gap",
                "template": "T02",
                "priority": "hard",
                "business_label": "B区7日与9日均需2名夜班",
                "params": {
                    "shifts": {"codes": ["N"]},
                    "dates": {"dates": ["2026-12-07", "2026-12-09"]},
                    "min": 2,
                },
            }
        ],
    )
    # Relax monthly_night_max=4 for Case A so ONLY 48h interval triggers!
    _set_gov(
        nd,
        wb,
        expected_version=1,
        night_interval_hours=48,
        monthly_night_max=4,
        consecutive_night_max=3,
    )

    db = Database(app_dsn)
    db.open()
    try:
        # Case A.1: Joint solve MUST reject!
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
                ward_period_pairs=[(wa, uuid.UUID(p_wa_w1["id"])), (wb, uuid.UUID(p_wb_w1["id"]))],
            )
        parsed_j = parse_problem(jsnap.problem)
        assert parsed_j.problem is not None, parsed_j.issues
        res_j = solve(parsed_j.problem, SolveOptions(time_limit_s=5))
        assert res_j.status == "infeasible", (
            f"Joint solve MUST reject NA1 working two WB nights < 48h apart! roster={res_j.roster}"
        )

        # Case A.2: Ward B single-ward / split re-validation (head_nurse scope [wb] ONLY!)
        wb_assigns_case_a = [
            {
                "staff": "B1",
                "staff_id": b1["id"],
                "date": d,
                "slot": "primary",
                "shift_code": "N" if d in ("2026-12-07", "2026-12-09") else OFF_CODE,
                "service_scope": {"level": "ward", "id": str(wb)},
            }
            for d in WEEK1_DATES
        ] + [
            {
                "staff": "NA1",
                "staff_id": na1["id"],
                "home_ward_id": str(wa),
                "date": d,
                "slot": "primary",
                "shift_code": "N",
                "is_external_support": True,
                "service_scope": {"level": "ward", "id": str(wb)},
            }
            for d in ("2026-12-07", "2026-12-09")
        ]
        wb_cells_case_a = {
            "B1": ["N", OFF_CODE, "N", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE],
        }
        with db.tx(
            env["tenant"],
            read_ward_ids=[wb],
            write_ward_ids=[wb],
            actor_role="head_nurse",
        ) as conn:
            p_wb1_row = conn.execute(
                "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p_wb_w1["id"]),)
            ).fetchone()
            assert p_wb1_row is not None
            snap_wb1 = build_single_snapshot(conn, wb, p_wb1_row)
            prob_wb1 = parse_problem(snap_wb1.problem).problem
            assert prob_wb1 is not None
            val_wb1 = validation(
                prob_wb1,
                cells_to_roster(wb_cells_case_a, date(2026, 12, 7)),
                assignments=wb_assigns_case_a,
                ward_id=wb,
                conn=conn,
            )
            viol_ids_wb1 = {v["rule_id"] for v in val_wb1["violations"]}
            assert "gov-night-interval" in viol_ids_wb1, (
                f"Ward B revalidation MUST reject external NA1 < 48h nights: {val_wb1}"
            )

        # Case A.3: Ward A float-out re-validation & /quality MUST reject under BOTH
        # dept_head_nurse ([wa, wb]) AND real Ward A head_nurse ([wa] ONLY, Ward B outside RLS)!
        wa_assigns_case_a = [
            {
                "staff": "NA1",
                "staff_id": na1["id"],
                "date": d,
                "slot": "primary",
                "shift_code": "N" if d in ("2026-12-07", "2026-12-09") else OFF_CODE,
                "is_night": d in ("2026-12-07", "2026-12-09"),
                "segments": (
                    [{"start": "22:00", "end": "08:00", "day_offset": 0}]
                    if d in ("2026-12-07", "2026-12-09")
                    else []
                ),
                "service_scope": {
                    "level": "ward",
                    "id": str(wb if d in ("2026-12-07", "2026-12-09") else wa),
                },
            }
            for d in WEEK1_DATES
        ]
        wa_cells_case_a = {
            "NA1": ["N", OFF_CODE, "N", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE],
        }
        for role_name, r_wards in (
            ("dept_head_nurse", [wa, wb]),
            ("head_nurse", [wa]),
        ):
            with db.tx(
                env["tenant"],
                read_ward_ids=r_wards,
                write_ward_ids=[wa],
                actor_role=role_name,
            ) as conn:
                p_wa1_row = conn.execute(
                    "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p_wa_w1["id"]),)
                ).fetchone()
                assert p_wa1_row is not None
                snap_wa1 = build_single_snapshot(conn, wa, p_wa1_row)
                prob_wa1 = parse_problem(snap_wa1.problem).problem
                assert prob_wa1 is not None
                roster_wa1 = cells_to_roster(wa_cells_case_a, date(2026, 12, 7))
                val_wa1 = validation(
                    prob_wa1,
                    roster_wa1,
                    assignments=wa_assigns_case_a,
                    ward_id=wa,
                    conn=conn,
                )
                viol_ids_wa1 = {v["rule_id"] for v in val_wa1["violations"]}
                assert "gov-night-interval" in viol_ids_wa1, (
                    f"Ward A float-out revalidation ({role_name}, wards={r_wards}) "
                    f"MUST reject < 48h nights: {val_wa1}"
                )
                qual_wa1 = quality_report(
                    prob_wa1,
                    roster_wa1,
                    assignments=wa_assigns_case_a,
                    ward_id=wa,
                    conn=conn,
                )
                assert qual_wa1["hard_violations"] == val_wa1["hard_violations"]
                qual_rule_ids = {r["rule_id"] for r in qual_wa1["rules"]}
                assert "gov-night-interval" in qual_rule_ids, qual_wa1["rules"]

        # ---- Case B: Monthly night cap = 1, NA1 already has 1 published night on 2026-12-07
        _set_gov(
            nd,
            wb,
            expected_version=2,
            night_interval_hours=48,
            monthly_night_max=1,
            consecutive_night_max=2,
        )
        # Seed Week 1 published float-out night for NA1 on 2026-12-07 (Ward A published roster)
        w1_pub_assigns = [
            {
                "assignment_id": str(uuid.uuid4()),
                "staff": "NA1",
                "staff_id": na1["id"],
                "date": "2026-12-07",
                "slot": "primary",
                "shift_code": "N",
                "is_night": True,
                "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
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
                wa,
                uuid.UUID(p_wa_w1["id"]),
                Jsonb({"NA1": ["N"] + [OFF_CODE] * 6}),
                Jsonb(w1_pub_assigns),
            ),
        )
        owner.execute(
            "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
            (uuid.UUID(p_wa_w1["id"]),),
        )

        # In Week 2 (2026-12-14..20, same calendar month, far beyond 48h from Dec 7!),
        # Ward B requires 2 nights on Dec 16 -> NA1 would get a 2nd night in December!
        _set_rules(
            hb,
            wb,
            [
                {
                    "id": "wb-need-2n-w2",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": "B区16日需2名夜班",
                    "params": {
                        "shifts": {"codes": ["N"]},
                        "dates": {"dates": ["2026-12-16"]},
                        "min": 2,
                    },
                }
            ],
            expected_version=1,
        )

        # Case B.1: Joint solve on Week 2 MUST reject!
        with db.tx(
            env["tenant"],
            read_ward_ids=[wa, wb],
            write_ward_ids=[wa, wb],
            read_department_ids=[dept],
            write_department_ids=[dept],
            actor_role="dept_head_nurse",
        ) as conn:
            jsnap2 = build_joint_snapshot(
                conn,
                tenant_id=env["tenant"],
                department_id=dept,
                ward_period_pairs=[(wa, uuid.UUID(p_wa_w2["id"])), (wb, uuid.UUID(p_wb_w2["id"]))],
            )
        parsed_j2 = parse_problem(jsnap2.problem)
        assert parsed_j2.problem is not None, parsed_j2.issues
        res_j2 = solve(parsed_j2.problem, SolveOptions(time_limit_s=5))
        assert res_j2.status == "infeasible", (
            f"Joint solve MUST reject NA1 exceeding monthly_night_max=1! roster={res_j2.roster}"
        )

        # Case B.2: Ward B single-ward revalidation under Ward B head_nurse scope [wb] ONLY!
        wb_assigns_case_b = [
            {
                "staff": "B1",
                "staff_id": b1["id"],
                "date": d,
                "slot": "primary",
                "shift_code": "N" if d == "2026-12-16" else OFF_CODE,
                "service_scope": {"level": "ward", "id": str(wb)},
            }
            for d in WEEK2_DATES
        ] + [
            {
                "staff": "NA1",
                "staff_id": na1["id"],
                "home_ward_id": str(wa),
                "date": "2026-12-16",
                "slot": "primary",
                "shift_code": "N",
                "is_external_support": True,
                "service_scope": {"level": "ward", "id": str(wb)},
            }
        ]
        wb_cells_case_b = {
            "B1": [OFF_CODE, OFF_CODE, "N", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE],
        }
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
            snap_wb2 = build_single_snapshot(conn, wb, p_wb2_row)
            prob_wb2 = parse_problem(snap_wb2.problem).problem
            assert prob_wb2 is not None
            val_wb2 = validation(
                prob_wb2,
                cells_to_roster(wb_cells_case_b, date(2026, 12, 14)),
                assignments=wb_assigns_case_b,
                ward_id=wb,
                conn=conn,
            )
            viol_ids_wb2 = {v["rule_id"] for v in val_wb2["violations"]}
            assert "gov-monthly-night-max" in viol_ids_wb2, (
                f"Ward B revalidation MUST reject external NA1 exceeding monthly cap: {val_wb2}"
            )

        # Case B.3: Real Ward A head_nurse ([wa] ONLY, Ward B outside RLS) validating a Week 2
        # float-out night for NA1 MUST also enforce Ward B's monthly_night_max=1!
        wa_assigns_case_b = [
            {
                "staff": "NA1",
                "staff_id": na1["id"],
                "date": d,
                "slot": "primary",
                "shift_code": "N" if d == "2026-12-16" else OFF_CODE,
                "is_night": d == "2026-12-16",
                "segments": (
                    [{"start": "22:00", "end": "08:00", "day_offset": 0}]
                    if d == "2026-12-16"
                    else []
                ),
                "service_scope": {
                    "level": "ward",
                    "id": str(wb if d == "2026-12-16" else wa),
                },
            }
            for d in WEEK2_DATES
        ]
        wa_cells_case_b = {
            "NA1": [OFF_CODE, OFF_CODE, "N", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE],
        }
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
            snap_wa2 = build_single_snapshot(conn, wa, p_wa2_row)
            prob_wa2 = parse_problem(snap_wa2.problem).problem
            assert prob_wa2 is not None
            val_wa2 = validation(
                prob_wa2,
                cells_to_roster(wa_cells_case_b, date(2026, 12, 14)),
                assignments=wa_assigns_case_b,
                ward_id=wa,
                conn=conn,
            )
            viol_ids_wa2 = {v["rule_id"] for v in val_wa2["violations"]}
            assert "gov-monthly-night-max" in viol_ids_wa2, (
                f"Ward A head_nurse float-out MUST enforce Ward B monthly_night_max=1: {val_wa2}"
            )
    finally:
        db.close()


def test_r4a_fix2_home_off_never_masks_external_support_night(
    owner: psycopg.Connection,
    app_dsn: str,
    client: Any,
) -> None:
    """Fix 2 [P1]: When Home Ward A published OFF/day on day D while Ward C published an
    external-support night N on day D for NA1, published_support_staff_night_audit(wb, ...)
    MUST return N (never drop it behind Home Ward OFF) and Ward B revalidation MUST enforce
    48h interval & monthly night cap."""
    env = _setup_org(owner, client, "r4a-fix2-off-mask")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]
    wc = admin.create_ward(
        owner, env["tenant"], "WC", "夜班二区", [env["campus"]], department_id=dept
    )
    hc_uid = admin.create_user(owner, env["tenant"], "C区护长", "head_nurse", [wc])
    hc = Api(client, admin.issue_token(owner, hc_uid))

    # Day-only Home Ward A; Night-capable Ward B & Ward C
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, OFF)
    for w_api, wid in ((hb, wb), (hc, wc)):
        _add_shift(w_api, wid, A)
        _add_shift(w_api, wid, N)
        _add_shift(w_api, wid, OFF)
    _set_gov(nd, wb, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=2)

    na1 = _add_staff(ha, wa, "NA1", "E-FIX2-NA1", "护A1")
    b1 = _add_staff(hb, wb, "B1", "E-FIX2-B1", "护B1")
    _grant_support(dh, dept, na1["id"], wa, wb)
    _grant_support(dh, dept, na1["id"], wa, wc)

    p_wa_w1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    p_wc_w1 = _add_period(hc, wc, "2026-12-07", "2026-12-13")
    p_wb_w1 = _add_period(hb, wb, "2026-12-07", "2026-12-13")
    p_wb_w2 = _add_period(hb, wb, "2026-12-14", "2026-12-20")

    # Home Ward A publishes OFF on 2026-12-07 (and day shift A on 2026-12-08) for NA1
    wa_pub = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "NA1",
            "staff_id": na1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": "A" if d == "2026-12-08" else OFF_CODE,
            "is_night": False,
            "segments": (
                [{"start": "08:00", "end": "16:00", "day_offset": 0}] if d == "2026-12-08" else []
            ),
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
            Jsonb({"NA1": [OFF_CODE, "A"] + [OFF_CODE] * 5}),
            Jsonb(wa_pub),
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (uuid.UUID(p_wa_w1["id"]),),
    )

    # Ward C publishes external-support night N on 2026-12-07 for NA1!
    wc_pub = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "NA1",
            "staff_id": na1["id"],
            "home_ward_id": str(wa),
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "N",
            "is_night": True,
            "is_external_support": True,
            "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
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

    db = Database(app_dsn)
    db.open()
    try:
        with db.tx(
            env["tenant"],
            read_ward_ids=[wb],
            write_ward_ids=[wb],
            actor_role="head_nurse",
        ) as conn:
            # 1. Direct SQL audit MUST return Ward C's external night N on 2026-12-07
            sup_rows = conn.execute(
                "SELECT staff_code, work_date, shift_code, source_ward_id, night_status "
                "FROM published_support_staff_night_audit(%s, '2026-12-01', '2026-12-31')",
                (wb,),
            ).fetchall()
            assert len(sup_rows) == 1, sup_rows
            assert sup_rows[0]["staff_code"] == "NA1"
            assert sup_rows[0]["work_date"] == date(2026, 12, 7)
            assert sup_rows[0]["shift_code"] == "N"
            assert sup_rows[0]["source_ward_id"] == wc
            assert sup_rows[0]["night_status"] == "true"

            # 2. Ward B Week 1 revalidation: assigning NA1 night N on 2026-12-09 (<48h from
            #    2026-12-07 22:00-08:00) MUST reject with gov-night-interval!
            p_wb1_row = conn.execute(
                "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p_wb_w1["id"]),)
            ).fetchone()
            assert p_wb1_row is not None
            prob_wb1 = parse_problem(build_single_snapshot(conn, wb, p_wb1_row).problem).problem
            assert prob_wb1 is not None
            val_48h = validation(
                prob_wb1,
                cells_to_roster({"B1": [OFF_CODE] * 7}, date(2026, 12, 7)),
                assignments=[
                    {
                        "staff": "B1",
                        "staff_id": b1["id"],
                        "date": d,
                        "slot": "primary",
                        "shift_code": OFF_CODE,
                        "service_scope": {"level": "ward", "id": str(wb)},
                    }
                    for d in WEEK1_DATES
                ]
                + [
                    {
                        "staff": "NA1",
                        "staff_id": na1["id"],
                        "home_ward_id": str(wa),
                        "date": "2026-12-09",
                        "slot": "primary",
                        "shift_code": "N",
                        "is_external_support": True,
                        "service_scope": {"level": "ward", "id": str(wb)},
                    }
                ],
                ward_id=wb,
                conn=conn,
            )
            assert "gov-night-interval" in {v["rule_id"] for v in val_48h["violations"]}, val_48h

            # 3. Ward B Week 2 revalidation: assigning NA1 night N on 2026-12-16 MUST reject
            #    with gov-monthly-night-max (monthly_night_max=1 already consumed by Ward C)!
            p_wb2_row = conn.execute(
                "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p_wb_w2["id"]),)
            ).fetchone()
            assert p_wb2_row is not None
            prob_wb2 = parse_problem(build_single_snapshot(conn, wb, p_wb2_row).problem).problem
            assert prob_wb2 is not None
            val_cap = validation(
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
                        "date": "2026-12-16",
                        "slot": "primary",
                        "shift_code": "N",
                        "is_external_support": True,
                        "service_scope": {"level": "ward", "id": str(wb)},
                    }
                ],
                ward_id=wb,
                conn=conn,
            )
            assert "gov-monthly-night-max" in {v["rule_id"] for v in val_cap["violations"]}, val_cap
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 2. [P0-2] Custom user hard rule starting with `season-` across season switch
# ---------------------------------------------------------------------------


def test_r4a_p0_2_custom_season_prefix_rule_parity_across_season_switch(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """Same hard T03 ban on seasonal night shift N given (a) `custom-night-ban` and
    (b) `season-night-ban` on mid-week cross-season week 2026-04-27..2026-05-03 MUST produce
    IDENTICAL verdicts across solve, manual save, and /validate."""
    seasonal_n = {
        "code": "N",
        "display_name": "季节夜班",
        "color": "#531dab",
        "state": "work",
        "segments": [{"start": "21:00", "end": "07:00"}],
        "summer_segments": [{"start": "22:00", "end": "08:00"}],
        "winter_summer_schedule": {
            "enabled": True,
            "summer_start_mmdd": "05-01",
            "summer_end_mmdd": "09-30",
        },
        "paid_minutes": 480,
        "tags": ["night"],
        "is_night": True,
    }

    verdicts: dict[str, dict[str, Any]] = {}
    for rule_id in ("custom-night-ban", "season-night-ban"):
        env = _setup_org(owner, client, f"r4a-p02-{rule_id}")
        wa, ha = env["wa"], env["ha"]
        _add_shift(ha, wa, seasonal_n)
        _add_shift(ha, wa, A)
        _add_shift(ha, wa, OFF)
        _add_staff(ha, wa, "N1", f"E-{rule_id}-1", "护1")
        _add_staff(ha, wa, "N2", f"E-{rule_id}-2", "护2")
        _set_rules(
            ha,
            wa,
            [
                {
                    "id": rule_id,
                    "template": "T03",
                    "priority": "hard",
                    "business_label": "N1禁排夜班",
                    "params": {
                        "staff": {"ids": ["N1"]},
                        "shifts": {"codes": ["N"]},
                        "mode": "deny",
                    },
                },
                {
                    "id": "need-n",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": "每日夜班1人",
                    "params": {"shifts": {"codes": ["N"]}, "min": 1},
                },
            ],
        )
        p = _add_period(ha, wa, "2026-04-27", "2026-05-03")

        # 1) Solve: N1 must NEVER receive N on any day (including May 01..03 summer N.1!)
        r_job = ha.post(f"/wards/{wa}/periods/{p['id']}/solve-jobs", {"time_limit_s": 5})
        assert r_job.status_code == 202, r_job.text
        _run_worker_once(app_dsn)
        rv1 = owner.execute(
            "SELECT cells, hard_violations FROM roster_version "
            "WHERE period_id = %s AND version = 1",
            (uuid.UUID(p["id"]),),
        ).fetchone()
        assert rv1 is not None
        assert rv1[1] == 0
        n1_summer_codes = rv1[0]["N1"][4:]
        assert "N" not in n1_summer_codes, f"{rule_id} failed during solve: {rv1[0]}"

        # 2) /validate & manual save violating the rule on summer date 2026-05-02
        bad_cells = {
            "N1": [OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, "N", OFF_CODE],
            "N2": ["N", "N", "N", "N", "N", OFF_CODE, "N"],
        }
        r_val = ha.post(
            f"/wards/{wa}/periods/{p['id']}/rosters/validate",
            {"base_version": 1, "cells": bad_cells},
        )
        assert r_val.status_code == 200, r_val.text
        val_body = r_val.json()

        r_save = ha.post(
            f"/wards/{wa}/periods/{p['id']}/rosters",
            {"expected_version": 1, "cells": bad_cells},
        )
        assert r_save.status_code == 201, r_save.text
        save_body = r_save.json()

        verdicts[rule_id] = {
            "validate_hard": val_body["hard_violations"],
            "validate_has_rule": any(v["rule_id"] == rule_id for v in val_body["violations"]),
            "save_hard": save_body["hard_violations"],
            "save_publishable": save_body["publishable"],
        }

    assert verdicts["custom-night-ban"] == {
        "validate_hard": 1,
        "validate_has_rule": True,
        "save_hard": 1,
        "save_publishable": False,
    }
    assert verdicts["season-night-ban"] == verdicts["custom-night-ban"], verdicts

    # Reserved system prefix `season-sys:` rejected for user rules
    env_res = _setup_org(owner, client, "r4a-p02-reserved")
    _add_shift(env_res["ha"], env_res["wa"], A)
    _add_shift(env_res["ha"], env_res["wa"], OFF)
    _add_staff(env_res["ha"], env_res["wa"], "N1", "E-RES-1", "护1")
    r_bad = env_res["ha"].put(
        f"/wards/{env_res['wa']}/rule-set",
        {
            "expected_version": 0,
            "rules": [
                {
                    "rule": {
                        "id": "season-sys:spoof",
                        "template": "T03",
                        "priority": "hard",
                        "business_label": "伪造系统规则",
                        "params": {"shifts": {"codes": ["A"]}, "mode": "deny"},
                    },
                    "meta": {"reason": "测试保留前缀"},
                }
            ],
        },
    )
    assert r_bad.status_code == 422, r_bad.text


# ---------------------------------------------------------------------------
# 3. [P0-3] 3-state historical night audit (unverified fail-closed + no reverse flip)
# ---------------------------------------------------------------------------


def test_r4a_p0_3_legacy_evening_shift_unverified_blocks_and_template_flip_safe(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """(A) Legacy 16:00-23:00 shift (no is_night, no night/day tag, no gov-night rule) ->
        unrelated swap in same week -> Week 2 /validate AND /publish MUST block with
        HISTORICAL_NIGHT_STATUS_UNVERIFIED ('历史夜班性质待核实')!
    (B) Old published day shift (08:00-16:00, tagged 'day') -> flip current template is_night=True
        keeping segments unchanged -> old day shift is NEVER retroactively counted as night!"""
    # ---- Part A: Legacy 16:00-23:00 shift fails closed ----
    env = _setup_org(owner, client, "r4a-p03-unverified")
    wa, ha, nd = env["wa"], env["ha"], env["nd"]
    ev_shift = {
        "code": "EV",
        "display_name": "小夜班",
        "color": "#722ed1",
        "state": "work",
        "segments": [{"start": "16:00", "end": "23:00"}],
        "paid_minutes": 420,
        "tags": [],
        "is_night": True,
    }
    _add_shift(ha, wa, A)
    ev_created = _add_shift(ha, wa, ev_shift)
    _add_shift(ha, wa, OFF)
    _set_gov(nd, wa, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=2)

    n1 = _add_staff(ha, wa, "N1", "E-P03A-1", "护1")
    n2 = _add_staff(ha, wa, "N2", "E-P03A-2", "护2")
    n3 = _add_staff(ha, wa, "N3", "E-P03A-3", "护3")

    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    p2 = _add_period(ha, wa, "2026-12-14", "2026-12-20")

    # Seed legacy published v1 of p1: EV has 16:00-23:00, NO is_night, NO tags, NO gov-night-* rule
    legacy_prob = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-13", "timezone": "Asia/Shanghai"},
        "shift_types": [
            {
                "code": "A",
                "display_name": "白班",
                "state": "work",
                "segments": [{"start": "08:00", "end": "16:00", "day_offset": 0}],
                "paid_minutes": 480,
                "tags": ["day"],
            },
            {
                "code": "EV",
                "display_name": "小夜班",
                "state": "work",
                "segments": [{"start": "16:00", "end": "23:00", "day_offset": 0}],
                "paid_minutes": 420,
                "tags": [],
            },
            {
                "code": OFF_CODE,
                "display_name": "休",
                "state": "rest",
                "paid_minutes": 0,
                "tags": [],
            },
        ],
        "staff": [{"id": "N1"}, {"id": "N2"}, {"id": "N3"}],
        "rules": [],
    }
    si_id = uuid.uuid4()
    owner.execute(
        """
        INSERT INTO solve_input
            (id, tenant_id, ward_id, period_id, fingerprint, problem,
             rule_set_version, config_version, requests_version)
        VALUES (%s, %s, %s, %s, 'sha256:legacy-r4a-p03', %s, 0, 1, 0)
        """,
        (si_id, env["tenant"], wa, uuid.UUID(p1["id"]), Jsonb(legacy_prob)),
    )
    wa_scope = {"level": "ward", "id": str(wa)}
    v1_cells = {
        "N1": [OFF_CODE] * 6 + ["EV"],
        "N2": ["A"] + [OFF_CODE] * 6,
        "N3": [OFF_CODE] * 7,
    }
    v1_assigns = [
        {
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
                else ([{"start": "08:00", "end": "16:00", "day_offset": 0}] if code == "A" else [])
            ),
            "paid_minutes": 420 if code == "EV" else (480 if code == "A" else 0),
            "source": "manual",
        }
        for sc, sid, row in (
            ("N1", n1["id"], v1_cells["N1"]),
            ("N2", n2["id"], v1_cells["N2"]),
            ("N3", n3["id"], v1_cells["N3"]),
        )
        for d, code in zip(WEEK1_DATES, row, strict=True)
    ]
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, input_id, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'manual', %s, %s, %s, 0, 1, 0, 0, true,
             '{}'::jsonb, '[]'::jsonb, false)
        """,
        (
            uuid.uuid4(),
            env["tenant"],
            wa,
            uuid.UUID(p1["id"]),
            si_id,
            Jsonb(v1_cells),
            Jsonb(v1_assigns),
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (uuid.UUID(p1["id"]),),
    )

    # Flip live EV template to non-night day shift and add night shift N for Week 2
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
    _add_shift(ha, wa, N)

    # Unrelated swap between N2 and N3 on 2026-12-07 in Week 1 MUST succeed
    r_swap = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/swaps",
        {
            "expected_version": 1,
            "date": "2026-12-07",
            "staff_a": "N2",
            "staff_b": "N3",
        },
    )
    assert r_swap.status_code == 200, r_swap.text

    # Preserved N1 EV assignment in v2 must carry night_status='unknown' (never is_night=False)
    v2_assigns = owner.execute(
        "SELECT assignments FROM roster_version WHERE period_id = %s AND version = 2",
        (uuid.UUID(p1["id"]),),
    ).fetchone()
    assert v2_assigns is not None
    n1_ev = next(a for a in v2_assigns[0] if a["staff"] == "N1" and a["date"] == "2026-12-13")
    assert "is_night" not in n1_ev and n1_ev.get("night_status") == "unknown", n1_ev

    # Week 2: assign N1 night shift N on 2026-12-16 (same natural month, > 48h from Dec 13)
    w2_cells = {
        "N1": [OFF_CODE, OFF_CODE, "N", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE],
        "N2": [OFF_CODE] * 7,
        "N3": [OFF_CODE] * 7,
    }
    r_val2 = ha.post(
        f"/wards/{wa}/periods/{p2['id']}/rosters/validate",
        {"base_version": 0, "cells": w2_cells},
    )
    assert r_val2.status_code == 200, r_val2.text
    val2 = r_val2.json()
    assert val2["hard_violations"] >= 1, val2
    assert any(
        v["rule_id"] == HISTORICAL_NIGHT_UNVERIFIED_RULE_ID
        and HISTORICAL_NIGHT_UNVERIFIED_LABEL in v["label"]
        for v in val2["violations"]
    ), val2

    r_save2 = ha.post(
        f"/wards/{wa}/periods/{p2['id']}/rosters",
        {"expected_version": 0, "cells": w2_cells},
    )
    assert r_save2.status_code == 201, r_save2.text
    assert r_save2.json()["publishable"] is False

    # Fix 6 [P2]: /quality parity — MUST include HISTORICAL_NIGHT_STATUS_UNVERIFIED in
    # hard_violations and rules[] identically to /validate!
    r_qual2 = ha.get(f"/wards/{wa}/periods/{p2['id']}/rosters/1/quality")
    assert r_qual2.status_code == 200, r_qual2.text
    qual2 = r_qual2.json()
    assert qual2["hard_violations"] == val2["hard_violations"], (qual2, val2)
    assert any(
        r["rule_id"] == HISTORICAL_NIGHT_UNVERIFIED_RULE_ID and r["satisfied"] is False
        for r in qual2["rules"]
    ), qual2["rules"]

    r_pub2 = ha.post(
        f"/wards/{wa}/periods/{p2['id']}/publish",
        {"expected_version": 1, "version": 1},
    )
    assert_problem(r_pub2, 422, "PUBLISH_BLOCKED")
    assert HISTORICAL_NIGHT_UNVERIFIED_LABEL in r_pub2.text

    # ---- Part B: Reverse direction — flipping template is_night=True never reclassifies day ----
    env_b = _setup_org(owner, client, "r4a-p03-reverse-flip")
    wa_b, ha_b, nd_b = env_b["wa"], env_b["ha"], env_b["nd"]
    a_created = _add_shift(ha_b, wa_b, A)
    _add_shift(ha_b, wa_b, N)
    _add_shift(ha_b, wa_b, OFF)
    _set_gov(nd_b, wa_b, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=2)
    nb1 = _add_staff(ha_b, wa_b, "NB1", "E-P03B-1", "护B1")
    pb1 = _add_period(ha_b, wa_b, "2026-12-07", "2026-12-13")
    pb2 = _add_period(ha_b, wa_b, "2026-12-14", "2026-12-20")

    # Seed published Week 1 with old day shift A (08:00-16:00, tags=["day"], no is_night bool!)
    si_b = uuid.uuid4()
    owner.execute(
        """
        INSERT INTO solve_input
            (id, tenant_id, ward_id, period_id, fingerprint, problem,
             rule_set_version, config_version, requests_version)
        VALUES (%s, %s, %s, %s, 'sha256:legacy-r4a-p03b', %s, 0, 1, 0)
        """,
        (
            si_b,
            env_b["tenant"],
            wa_b,
            uuid.UUID(pb1["id"]),
            Jsonb(
                {
                    "schema_version": "nsched-problem/v1",
                    "horizon": {
                        "start": "2026-12-07",
                        "end": "2026-12-13",
                        "timezone": "Asia/Shanghai",
                    },
                    "shift_types": [
                        {
                            "code": "A",
                            "display_name": "白班",
                            "state": "work",
                            "segments": [{"start": "08:00", "end": "16:00", "day_offset": 0}],
                            "paid_minutes": 480,
                            "tags": ["day"],
                        },
                        {
                            "code": OFF_CODE,
                            "display_name": "休",
                            "state": "rest",
                            "paid_minutes": 0,
                            "tags": [],
                        },
                    ],
                    "staff": [{"id": "NB1"}],
                    "rules": [],
                }
            ),
        ),
    )
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, input_id, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'manual', %s, %s, %s, 0, 1, 0, 0, true,
             '{}'::jsonb, '[]'::jsonb, false)
        """,
        (
            uuid.uuid4(),
            env_b["tenant"],
            wa_b,
            uuid.UUID(pb1["id"]),
            si_b,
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
                        "shift_version": 1,
                        "service_scope": {"level": "ward", "id": str(wa_b)},
                        "segments": (
                            [{"start": "08:00", "end": "16:00", "day_offset": 0}]
                            if d == "2026-12-07"
                            else []
                        ),
                        "paid_minutes": 480 if d == "2026-12-07" else 0,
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

    # Flip live shift template A to is_night=True while keeping segments 08:00-16:00 UNCHANGED!
    r_flip_b = ha_b.patch(
        f"/wards/{wa_b}/shift-types/{a_created['id']}",
        {
            "expected_version": a_created["version"],
            "is_night": True,
            "tags": [],
        },
    )
    assert r_flip_b.status_code == 200, r_flip_b.text

    # Week 2: NB1 works 1 night shift N -> MUST succeed with 0 violations (old day shift A
    # was NOT retroactively counted as a night shift!).
    w2_b_cells = {"NB1": [OFF_CODE, OFF_CODE, "N", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE]}
    r_val_b = ha_b.post(
        f"/wards/{wa_b}/periods/{pb2['id']}/rosters/validate",
        {"base_version": 0, "cells": w2_b_cells},
    )
    assert r_val_b.status_code == 200, r_val_b.text
    assert r_val_b.json()["hard_violations"] == 0, r_val_b.json()

    r_save_b = ha_b.post(
        f"/wards/{wa_b}/periods/{pb2['id']}/rosters",
        {"expected_version": 0, "cells": w2_b_cells},
    )
    assert r_save_b.status_code == 201, r_save_b.text
    r_pub_b = ha_b.post(
        f"/wards/{wa_b}/periods/{pb2['id']}/publish",
        {"expected_version": 1, "version": 1},
    )
    assert r_pub_b.status_code == 200, r_pub_b.text

    # ---- Part C (Fix 4 [P1]): Joint solve MUST fail closed on unverified historical nights ----
    # Day-only Home Ward A has an unrecoverable legacy 16:00-23:00 shift EV published in Week 1,
    # and NA1 supports night-governed Ward B -> POST joint-solve-jobs MUST reject with 422
    # HISTORICAL_NIGHT_STATUS_UNVERIFIED, and write_joint_result() MUST also fail closed!
    env_c = _setup_org(owner, client, "r4a-p03-joint-fail-closed")
    wa_c, wb_c, dept_c = env_c["wa"], env_c["wb"], env_c["dept"]
    ha_c, hb_c, dh_c, nd_c = env_c["ha"], env_c["hb"], env_c["dh"], env_c["nd"]
    _add_shift(ha_c, wa_c, A)
    _add_shift(ha_c, wa_c, OFF)
    _add_shift(hb_c, wb_c, A)
    _add_shift(hb_c, wb_c, N)
    _add_shift(hb_c, wb_c, OFF)
    _set_gov(nd_c, wb_c, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=2)

    na_c = _add_staff(ha_c, wa_c, "NA1", "E-P03C-1", "护C1")
    _add_staff(hb_c, wb_c, "B1", "E-P03C-B1", "护CB1")
    _grant_support(dh_c, dept_c, na_c["id"], wa_c, wb_c)

    p_wa_c1 = _add_period(ha_c, wa_c, "2026-12-07", "2026-12-13")
    p_wa_c2 = _add_period(ha_c, wa_c, "2026-12-14", "2026-12-20")
    p_wb_c2 = _add_period(hb_c, wb_c, "2026-12-14", "2026-12-20")

    # First enqueue a joint job BEFORE the legacy unverified shift exists, so we can also verify
    # write_joint_result() defense-in-depth if an unverified shift lands while a job is in flight!
    r_j_ok = dh_c.post(
        f"/departments/{dept_c}/joint-solve-jobs",
        {
            "ward_periods": [
                {"ward_id": str(wa_c), "period_id": p_wa_c2["id"]},
                {"ward_id": str(wb_c), "period_id": p_wb_c2["id"]},
            ],
            "time_limit_s": 5,
        },
    )
    assert r_j_ok.status_code == 202, r_j_ok.text
    in_flight_job_id = uuid.UUID(r_j_ok.json()["id"])

    # Now publish an unrecoverable legacy 16:00-23:00 EV shift on day-only Home Ward A in Week 1
    si_c = uuid.uuid4()
    owner.execute(
        """
        INSERT INTO solve_input
            (id, tenant_id, ward_id, period_id, fingerprint, problem,
             rule_set_version, config_version, requests_version)
        VALUES (%s, %s, %s, %s, 'sha256:legacy-r4a-p03c', %s, 0, 1, 0)
        """,
        (
            si_c,
            env_c["tenant"],
            wa_c,
            uuid.UUID(p_wa_c1["id"]),
            Jsonb(
                {
                    "schema_version": "nsched-problem/v1",
                    "horizon": {
                        "start": "2026-12-07",
                        "end": "2026-12-13",
                        "timezone": "Asia/Shanghai",
                    },
                    "shift_types": [
                        {
                            "code": "EV",
                            "display_name": "晚班",
                            "state": "work",
                            "segments": [{"start": "16:00", "end": "23:00", "day_offset": 0}],
                            "paid_minutes": 420,
                            "tags": ["evening"],
                        },
                        {
                            "code": OFF_CODE,
                            "display_name": "休",
                            "state": "rest",
                            "paid_minutes": 0,
                            "tags": [],
                        },
                    ],
                    "staff": [{"id": "NA1"}],
                    "rules": [],
                }
            ),
        ),
    )
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, input_id, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'manual', %s, %s, %s, 0, 1, 0, 0, true,
             '{}'::jsonb, '[]'::jsonb, false)
        """,
        (
            uuid.uuid4(),
            env_c["tenant"],
            wa_c,
            uuid.UUID(p_wa_c1["id"]),
            si_c,
            Jsonb({"NA1": [OFF_CODE] * 6 + ["EV"]}),
            Jsonb(
                [
                    {
                        "assignment_id": str(uuid.uuid4()),
                        "staff": "NA1",
                        "staff_id": na_c["id"],
                        "date": "2026-12-13",
                        "slot": "primary",
                        "shift_code": "EV",
                        "shift_version": 1,
                        "service_scope": {"level": "ward", "id": str(wa_c)},
                        "segments": [{"start": "16:00", "end": "23:00", "day_offset": 0}],
                        "paid_minutes": 420,
                        "source": "manual",
                    }
                ]
            ),
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (uuid.UUID(p_wa_c1["id"]),),
    )

    # Complete the in-flight joint job via write_joint_result -> MUST NOT adopt or mark publishable!
    db_c = Database(app_dsn)
    db_c.open()
    try:
        with db_c.tx(
            env_c["tenant"],
            read_ward_ids=[wa_c, wb_c],
            write_ward_ids=[wa_c, wb_c],
            read_department_ids=[dept_c],
            write_department_ids=[dept_c],
            actor_role="worker",
        ) as conn:
            jrow = conn.execute(
                "SELECT * FROM joint_solve_job WHERE id = %s", (in_flight_job_id,)
            ).fetchone()
            assert jrow is not None
            jw_rows = conn.execute(
                "SELECT * FROM joint_solve_job_ward WHERE joint_job_id = %s "
                "ORDER BY ward_id, week_index",
                (in_flight_job_id,),
            ).fetchall()
            parsed_inf = parse_problem(jrow["problem"])
            assert parsed_inf.problem is not None
            res_inf = solve(parsed_inf.problem, SolveOptions(time_limit_s=5))
            write_joint_result(
                conn,
                job=jrow,
                job_wards=jw_rows,
                tenant_id=env_c["tenant"],
                problem=parsed_inf.problem,
                result=res_inf,
            )
            j_after = conn.execute(
                "SELECT status, publishable FROM joint_solve_job WHERE id = %s",
                (in_flight_job_id,),
            ).fetchone()
            assert j_after is not None and j_after["publishable"] is False, j_after
            jw_after = conn.execute(
                "SELECT adopted, stale_rejected FROM joint_solve_job_ward WHERE joint_job_id = %s",
                (in_flight_job_id,),
            ).fetchall()
            assert all(r["adopted"] is False and r["stale_rejected"] is True for r in jw_after), (
                jw_after
            )
    finally:
        db_c.close()

    # Now attempting to create a NEW joint solve job MUST fail closed immediately with 422
    # HISTORICAL_NIGHT_STATUS_UNVERIFIED!
    r_j_block = dh_c.post(
        f"/departments/{dept_c}/joint-solve-jobs",
        {
            "ward_periods": [
                {"ward_id": str(wa_c), "period_id": p_wa_c2["id"]},
                {"ward_id": str(wb_c), "period_id": p_wb_c2["id"]},
            ],
            "time_limit_s": 5,
        },
    )
    assert_problem(r_j_block, 422, HISTORICAL_NIGHT_UNVERIFIED_RULE_ID)
    assert HISTORICAL_NIGHT_UNVERIFIED_LABEL in r_j_block.text


# ---------------------------------------------------------------------------
# 4. [P1-5] Frozen primary shift fixed-lock conflict must NEVER be masked
# ---------------------------------------------------------------------------


def test_r4a_p1_5_frozen_primary_shift_fixed_lock_conflict_local_and_cross_ward() -> None:
    """When fixed lock expects shift A on (S1, 2026-12-07) and candidate is frozen-segment
    shift B (FZ1.B), BOTH local AND cross-ward revalidation MUST report a 'fixed' hard violation.
    Conversely, frozen shift A (FZ1.A, matching original shift code A) MUST pass."""
    base_problem = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-07", "timezone": "Asia/Shanghai"},
        "shift_types": [
            {
                "code": "A",
                "display_name": "白班A",
                "state": "work",
                "segments": [{"start": "08:00", "end": "16:00"}],
                "paid_minutes": 480,
                "tags": ["day"],
            },
            {
                "code": "B",
                "display_name": "中班B",
                "state": "work",
                "segments": [{"start": "14:00", "end": "22:00"}],
                "paid_minutes": 480,
                "tags": ["evening"],
            },
            {
                "code": "OFF",
                "display_name": "休",
                "state": "rest",
                "counts_as_rest_day": True,
                "counts_as_work_day": False,
                "paid_minutes": 0,
            },
        ],
        "staff": [{"id": "S1"}],
        "rules": [],
        "fixed": [
            {
                "staff_id": "S1",
                "date": "2026-12-07",
                "shift_code": "A",
                "reason": "locked",
            }
        ],
    }
    parsed = parse_problem(base_problem)
    assert parsed.problem is not None, parsed.issues
    d0 = date(2026, 12, 7)

    # Candidate assigns frozen-segment B (differs from template B 14:00-22:00 -> creates FZ1.B!)
    bad_local_assign = [
        {
            "staff": "S1",
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "B",
            "segments": [{"start": "15:00", "end": "23:00", "day_offset": 0}],
            "paid_minutes": 480,
            "is_night": False,
            "service_scope": {"level": "ward", "id": "W1"},
        }
    ]
    res_local = validation(
        parsed.problem, {("S1", d0): "B"}, assignments=bad_local_assign, ward_id="W1"
    )
    assert res_local["hard_violations"] >= 1, res_local
    assert any(v["rule_id"] == "fixed" for v in res_local["violations"]), res_local

    # Cross-ward re-validation path (with an external supporter present)
    bad_cw_assign = bad_local_assign + [
        {
            "staff": "EXT1",
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "A",
            "is_external_support": True,
            "home_ward_id": "W2",
            "service_scope": {"level": "ward", "id": "W1"},
        }
    ]
    res_cw = validation(parsed.problem, {("S1", d0): "B"}, assignments=bad_cw_assign, ward_id="W1")
    assert res_cw["hard_violations"] >= 1, res_cw
    assert any(v["rule_id"] == "fixed" for v in res_cw["violations"]), res_cw

    # Positive control: candidate keeps locked shift A with frozen segments -> 0 fixed violations!
    ok_local_assign = [
        {
            "staff": "S1",
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "A",
            "segments": [{"start": "07:30", "end": "15:30", "day_offset": 0}],
            "paid_minutes": 480,
            "is_night": False,
            "service_scope": {"level": "ward", "id": "W1"},
        }
    ]
    res_ok_local = validation(
        parsed.problem, {("S1", d0): "A"}, assignments=ok_local_assign, ward_id="W1"
    )
    assert res_ok_local["hard_violations"] == 0, res_ok_local
    res_ok_cw = validation(
        parsed.problem,
        {("S1", d0): "A"},
        assignments=ok_local_assign + [bad_cw_assign[-1]],
        ward_id="W1",
    )
    assert res_ok_cw["hard_violations"] == 0, res_ok_cw


# ---------------------------------------------------------------------------
# 5. [P1-7] `/quality` parity with solver & `/validate` (standby + season + interns)
# ---------------------------------------------------------------------------


def test_r4a_p1_7_quality_parity_standby_seasonal_and_interns(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """On the SAME frozen roster version with explicit standby coverage, mid-week season switch,
    AND non-counting interns:
    - Solver, /validate, and /quality ALL report 0 hard violations and exact matching per-day
      coverage headcounts (standby counted for standby T02, interns excluded from coverage T02!).
    - When an intern alone works D (no regular nurse on D), BOTH /validate and /quality report
      0 coverage count and 1 hard violation."""
    env = _setup_org(owner, client, "r4a-p17-quality-parity")
    wa, ha, nd = env["wa"], env["ha"], env["nd"]

    seasonal_d = {
        "code": "D",
        "display_name": "季节白班",
        "color": "#52c41a",
        "state": "work",
        "segments": [{"start": "08:00", "end": "16:00"}],
        "summer_segments": [{"start": "10:00", "end": "18:00"}],
        "winter_summer_schedule": {
            "enabled": True,
            "summer_start_mmdd": "05-01",
            "summer_end_mmdd": "09-30",
        },
        "paid_minutes": 480,
        "tags": ["day"],
    }
    sb = {
        "code": "SB",
        "display_name": "傍晚备班",
        "color": "#722ed1",
        "state": "work",
        "segments": [{"start": "16:30", "end": "20:00"}],
        "paid_minutes": 0,
        "tags": ["standby"],
    }
    _add_shift(ha, wa, seasonal_d)
    _add_shift(ha, wa, sb)
    _add_shift(ha, wa, OFF)
    _set_gov(nd, wa, daily_work_minutes_max=720, mentor_capacity=2)

    _add_staff(ha, wa, "N1", "E-Q17-1", "护1", labels=["N2"], mentor_qualified=True)
    _add_staff(ha, wa, "N2", "E-Q17-2", "护2", labels=["N2"], mentor_qualified=True)
    _add_staff(ha, wa, "IN1", "E-Q17-3", "实习生1", labels=["实习生"])

    _set_rules(
        ha,
        wa,
        [
            {
                "id": "need-d",
                "template": "T02",
                "priority": "hard",
                "business_label": "每日白班1人",
                "params": {"shifts": {"codes": ["D"]}, "min": 1, "max": 1},
            },
            {
                "id": "need-sb",
                "template": "T02",
                "priority": "hard",
                "business_label": "每日备班1人",
                "params": {"shifts": {"codes": ["SB"]}, "min": 1, "max": 1},
            },
            # Encourage intern IN1 to work D on May 01 so we verify IN1 is NOT counted in need-d!
            {
                "id": "intern-works-may1",
                "template": "T11",
                "priority": "high",
                "business_label": "实习生5月1日跟班",
                "params": {
                    "staff": {"ids": ["IN1"]},
                    "dates": {"dates": ["2026-05-01"]},
                    "shifts": {"codes": ["D"]},
                    "kind": "prefer",
                },
            },
        ],
    )

    p = _add_period(ha, wa, "2026-04-27", "2026-05-03")
    r_job = ha.post(f"/wards/{wa}/periods/{p['id']}/solve-jobs", {"time_limit_s": 5})
    assert r_job.status_code == 202, r_job.text
    _run_worker_once(app_dsn)

    rv1 = owner.execute(
        "SELECT cells, assignments, hard_violations FROM roster_version "
        "WHERE period_id = %s AND version = 1",
        (uuid.UUID(p["id"]),),
    ).fetchone()
    assert rv1 is not None
    cells_v1, assigns_v1, hard_v1 = rv1
    assert hard_v1 == 0
    # Confirm intern IN1 actually worked D on 2026-05-01 alongside 1 regular nurse
    assert cells_v1["IN1"][4] == "D", cells_v1

    # /validate on v1 full assignments -> 0 hard violations
    r_val = ha.post(
        f"/wards/{wa}/periods/{p['id']}/rosters/validate",
        {"assignments": assigns_v1, "base_version": 1},
    )
    assert r_val.status_code == 200, r_val.text
    assert r_val.json()["hard_violations"] == 0, r_val.json()

    # /quality on v1 -> 0 hard violations, 100% coverage, standby=1/day, D=1/day (intern excluded)
    r_qual = ha.get(f"/wards/{wa}/periods/{p['id']}/rosters/1/quality")
    assert r_qual.status_code == 200, r_qual.text
    qual = r_qual.json()
    assert qual["hard_violations"] == 0, qual
    assert qual["coverage"]["rate"] == 1.0, qual["coverage"]
    d_cells = [c for c in qual["coverage"]["cells"] if c["rule_id"] == "need-d"]
    sb_cells = [c for c in qual["coverage"]["cells"] if c["rule_id"] == "need-sb"]
    assert len(d_cells) == 7 and all(c["assigned"] == 1 and c["ok"] for c in d_cells), d_cells
    assert len(sb_cells) == 7 and all(c["assigned"] == 1 and c["ok"] for c in sb_cells), sb_cells

    # Negative check: put ONLY intern IN1 on D on 2026-04-27 (N1 & N2 OFF), save v2 ->
    # BOTH /validate and /quality MUST report need-d assigned=0 (ok=False) & hard violation!
    v2_assigns = (
        [
            {
                "staff": "N1",
                "date": d,
                "slot": "primary",
                "shift_code": OFF_CODE if d == "2026-04-27" else "D",
            }
            for d in SEASON_DATES
        ]
        + [
            {"staff": "N2", "date": d, "slot": "primary", "shift_code": OFF_CODE}
            for d in SEASON_DATES
        ]
        + [{"staff": "N2", "date": d, "slot": "standby", "shift_code": "SB"} for d in SEASON_DATES]
        + [
            {
                "staff": "IN1",
                "date": d,
                "slot": "primary",
                "shift_code": "D" if d == "2026-04-27" else OFF_CODE,
            }
            for d in SEASON_DATES
        ]
    )
    r_v2 = ha.post(
        f"/wards/{wa}/periods/{p['id']}/rosters",
        {"expected_version": 1, "assignments": v2_assigns},
    )
    assert r_v2.status_code == 201, r_v2.text
    assert r_v2.json()["hard_violations"] >= 1

    r_qual2 = ha.get(f"/wards/{wa}/periods/{p['id']}/rosters/2/quality")
    assert r_qual2.status_code == 200, r_qual2.text
    qual2 = r_qual2.json()
    assert qual2["hard_violations"] == r_v2.json()["hard_violations"], (qual2, r_v2.json())
    apr27_d = next(
        c
        for c in qual2["coverage"]["cells"]
        if c["rule_id"] == "need-d" and c["date"] == "2026-04-27"
    )
    assert apr27_d["assigned"] == 0 and apr27_d["ok"] is False, apr27_d


# ---------------------------------------------------------------------------
# 6. [P2-1] Legacy `cells`-only client saving unchanged mid-week cross-season roster
# ---------------------------------------------------------------------------


def test_r4a_p2_1_legacy_cells_client_saves_unchanged_cross_season_roster(
    owner: psycopg.Connection, client: Any
) -> None:
    """Publishing a primary-only roster on a mid-week cross-season period (2026-04-27..2026-05-03)
    and then saving unchanged `cells` via legacy cells-only payload MUST succeed (201), NOT 409!"""
    env = _setup_org(owner, client, "r4a-p21-legacy-cells")
    wa, ha = env["wa"], env["ha"]

    seasonal_d = {
        "code": "D",
        "display_name": "季节白班",
        "color": "#52c41a",
        "state": "work",
        "segments": [{"start": "08:00", "end": "16:00"}],
        "summer_segments": [{"start": "10:00", "end": "18:00"}],
        "winter_summer_schedule": {
            "enabled": True,
            "summer_start_mmdd": "05-01",
            "summer_end_mmdd": "09-30",
        },
        "paid_minutes": 480,
        "tags": ["day"],
    }
    _add_shift(ha, wa, seasonal_d)
    _add_shift(ha, wa, OFF)
    _add_staff(ha, wa, "N1", "E-P21-1", "护1")
    p = _add_period(ha, wa, "2026-04-27", "2026-05-03")

    cells = {"N1": ["D"] * 7}
    r_v1 = ha.post(
        f"/wards/{wa}/periods/{p['id']}/rosters", {"expected_version": 0, "cells": cells}
    )
    assert r_v1.status_code == 201, r_v1.text
    r_pub = ha.post(
        f"/wards/{wa}/periods/{p['id']}/publish",
        {"expected_version": 1, "version": 1},
    )
    assert r_pub.status_code == 200, r_pub.text

    # Legacy cells-only client submits unchanged cells on the published cross-season period
    r_v2 = ha.post(
        f"/wards/{wa}/periods/{p['id']}/rosters",
        {"expected_version": 1, "cells": cells},
    )
    assert r_v2.status_code == 201, f"Bogus 409 on unchanged legacy cross-season cells: {r_v2.text}"


# ---------------------------------------------------------------------------
# 7. Migration 0028 upgrade/downgrade & fail-closed RLS/ACL audit
# ---------------------------------------------------------------------------


def test_r4a_0028_migration_roundtrip_and_rls_fail_closed(cluster: LocalCluster) -> None:
    """Verify 0027 -> 0028 -> 0027 -> 0028 clean round-trip and fail-closed ACLs/RLS."""
    db_name = f"t_r4a_0028_{uuid.uuid4().hex[:8]}"
    cluster.create_database(db_name)
    owner_url = cluster.url(OWNER_ROLE, db_name)
    owner_dsn = cluster.dsn(OWNER_ROLE, db_name)
    app_dsn = cluster.dsn("nsched_app", db_name)

    migrate.upgrade(owner_url, "0027")
    migrate.upgrade(owner_url, "0028")
    with psycopg.connect(owner_dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0028",)
        fns = {
            r[0]
            for r in conn.execute(
                "SELECT proname FROM pg_proc WHERE proname IN "
                "('published_external_night_audit', 'published_support_staff_night_audit', "
                "'published_external_night_assignments', "
                "'float_out_target_ward_night_governance')"
            ).fetchall()
        }
        assert fns == {
            "published_external_night_audit",
            "published_support_staff_night_audit",
            "published_external_night_assignments",
            "float_out_target_ward_night_governance",
        }
        # Verify PUBLIC has NO execute privilege and nsched_app HAS execute privilege
        for fn in (
            "public.published_external_night_audit(uuid, date, date)",
            "public.published_support_staff_night_audit(uuid, date, date)",
            "public.published_external_night_assignments(uuid, date, date)",
            "public.float_out_target_ward_night_governance(uuid, uuid)",
        ):
            pub_priv = conn.execute(
                "SELECT has_function_privilege('public', %s, 'EXECUTE')", (fn,)
            ).fetchone()
            app_priv = conn.execute(
                "SELECT has_function_privilege('nsched_app', %s, 'EXECUTE')", (fn,)
            ).fetchone()
            assert pub_priv == (False,), (fn, pub_priv)
            assert app_priv == (True,), (fn, app_priv)

        # Seed real published night shift + active support grant for direct SQL privacy checks
        t_id = admin.create_tenant(conn, "R4A-0028隐私校验医院")
        campus = admin.create_site(conn, t_id, "C1", "院区1")
        dept = admin.create_department(conn, t_id, "D1", "大科1", campus)
        wa = admin.create_ward(conn, t_id, "WA", "一区", [campus], department_id=dept)
        wb = admin.create_ward(conn, t_id, "WB", "二区", [campus], department_id=dept)
        wc = admin.create_ward(conn, t_id, "WC", "三区", [campus], department_id=dept)
        nd_uid = admin.create_user(conn, t_id, "护理部", "nursing_dept")
        sa_id = uuid.uuid4()
        conn.execute(
            "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
            "VALUES (%s, %s, %s, 'NA1', 'E-PRIV-1', '护A1')",
            (sa_id, t_id, wa),
        )
        grant_id = uuid.uuid4()
        conn.execute(
            "INSERT INTO staff_support_ward "
            "(id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (grant_id, t_id, dept, sa_id, wa, wb, nd_uid),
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
                (id, tenant_id, ward_id, period_id, version, source, cells, assignments,
                 rule_set_version, config_version, requests_version,
                 hard_violations, publishable, cell_sources, locks, has_multi_assignments)
            VALUES
                (%s, %s, %s, %s, 1, 'manual', '{"NA1":["N"]}'::jsonb, %s, 0, 1, 0, 0, true,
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
                            "shift_code": "N",
                            "is_night": True,
                            "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
                            "service_scope": {"level": "ward", "id": str(wa)},
                            "source": "manual",
                        }
                    ]
                ),
            ),
        )

    # Fail-closed under empty GUC, unauthorized ward, nurse role, AND revoked support grant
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
            assert (
                conn.execute(
                    "SELECT * FROM published_support_staff_night_audit("
                    "%s, '2026-12-01', '2026-12-31')",
                    (wb,),
                ).fetchall()
                == []
            )
        # Positive baseline before revocation: authorized head_nurse sees 1 row
        with db.tx(t_id, read_ward_ids=[wa], actor_role="head_nurse") as conn:
            assert (
                len(
                    conn.execute(
                        "SELECT * FROM published_external_night_audit("
                        "%s, '2026-12-01', '2026-12-31')",
                        (wa,),
                    ).fetchall()
                )
                == 1
            )
        with db.tx(t_id, read_ward_ids=[wb], actor_role="head_nurse") as conn:
            assert (
                len(
                    conn.execute(
                        "SELECT * FROM published_support_staff_night_audit("
                        "%s, '2026-12-01', '2026-12-31')",
                        (wb,),
                    ).fetchall()
                )
                == 1
            )
        # (b) Unauthorized ward (head_nurse with read_ward_ids=[wc]) -> 0 rows on BOTH helpers
        with db.tx(t_id, read_ward_ids=[wc], actor_role="head_nurse") as conn:
            assert (
                conn.execute(
                    "SELECT * FROM published_external_night_audit(%s, '2026-12-01', '2026-12-31')",
                    (wa,),
                ).fetchall()
                == []
            )
            assert (
                conn.execute(
                    "SELECT * FROM published_support_staff_night_audit("
                    "%s, '2026-12-01', '2026-12-31')",
                    (wb,),
                ).fetchall()
                == []
            )
        # (c) nurse role (even with read_ward_ids=[wa, wb]) -> 0 rows on BOTH helpers
        with db.tx(t_id, read_ward_ids=[wa, wb], actor_role="nurse") as conn:
            assert (
                conn.execute(
                    "SELECT * FROM published_external_night_audit(%s, '2026-12-01', '2026-12-31')",
                    (wa,),
                ).fetchall()
                == []
            )
            assert (
                conn.execute(
                    "SELECT * FROM published_support_staff_night_audit("
                    "%s, '2026-12-01', '2026-12-31')",
                    (wb,),
                ).fetchall()
                == []
            )
        # (a) Revoked support grant -> Ward B head_nurse MUST immediately get 0 rows!
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            conn.execute(
                "UPDATE staff_support_ward SET revoked_at = now() WHERE id = %s",
                (grant_id,),
            )
        with db.tx(t_id, read_ward_ids=[wb], actor_role="head_nurse") as conn:
            assert (
                conn.execute(
                    "SELECT * FROM published_support_staff_night_audit("
                    "%s, '2026-12-01', '2026-12-31')",
                    (wb,),
                ).fetchall()
                == []
            )
    finally:
        db.close()

    # Clean downgrade 0028 -> 0027 removes new helpers and preserves
    # published_external_night_assignments
    command.downgrade(migrate.config(owner_url), "0027")
    with psycopg.connect(owner_dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0027",)
        remaining = {
            r[0]
            for r in conn.execute(
                "SELECT proname FROM pg_proc WHERE proname IN "
                "('published_external_night_audit', 'published_support_staff_night_audit', "
                "'published_external_night_assignments', "
                "'float_out_target_ward_night_governance')"
            ).fetchall()
        }
        assert remaining == {"published_external_night_assignments"}

    # Re-upgrade 0027 -> 0028 succeeds cleanly
    migrate.upgrade(owner_url, "0028")
    with psycopg.connect(owner_dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0028",)
