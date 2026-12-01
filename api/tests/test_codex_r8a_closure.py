"""Codex Round-8A Closure Tests (P0-1, P0-2, P0-3 E2E, P1-1, P1-2).

Covers ALL backend requirements of Batch R8-A:
1. [P0-1] Multiple in-period night_status='unknown' shifts cannot escape counterfactual check:
   - 3 unknowns under monthly_night_max=1, night_interval_hours=12 -> /validate, /publish,
     AND /rosters/cell-candidates MUST REJECT with HISTORICAL_NIGHT_STATUS_UNVERIFIED!
   - Negative control: unrelated nurse with 1 unknown (no breach) is NOT flagged; when nurse A
     only has 1 unknown under cap=1, editing nurse B publishes 200.
2. [P0-2] Cross-week historical shifts preserve real frozen paid_minutes AND frozen segments
   even when is_night is unchanged:
   - (a) Sunday frozen night N (paid_minutes=600) mutated to day (480); hard T06 rolling 2-day
     max 960 min rejects Monday 8h (480) and allows Monday 6h (360) across single-ward,
     joint 7-day, AND joint 14-day.
   - (b) Sunday frozen day P (15:00-23:00, is_night=False) mutated to 08:00-16:00 (still
     is_night=False!); hard T05 min_rest=12h rejects Monday 08:00-16:00 (9h < 12h) and allows
     Monday 11:00-19:00 (12h >= 12h) across single-ward, joint 7-day, AND joint 14-day.
3. [P0-3 E2E] Third-ward independent night survives exact A/B mirror deduplication:
   - Host Ward B removes A's exact mirror, keeps Ward C's independent N -> B /validate & /publish
     REJECT; symmetric on Home Ward A -> A /validate & /publish REJECT; joint snapshot also
     preserves Ward C's independent N alongside A/B mirror; negative control without C passes.
4. [P1-1] Bidirectional cross-ward consistency guard across manual save AND change requests:
   - Reverse direction on Host Ward B: head_nurse omitting incoming external support -> 403
     FORBIDDEN_SERVICE_SCOPE; dept_head_nurse omitting while Home Ward A holds float-out -> 409
     CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED; keeping it intact while editing B1 -> 201 OK.
   - Formal change request (submit + approve-apply) targeting a float-out cell on Ward A ->
     REJECTED (403/409), leaving published roster & both wards intact; normal local swap succeeds.
5. [P1-2] cell_candidates preserves parent night_status='unknown' & frozen metadata when
   re-selecting the same shift code:
   - Opening a cell with night_status='unknown' on a pregnant nurse -> option for the SAME
     shift code reports compliant: false (matching /validate & /publish), while selecting a
     known compliant day shift reports compliant: true.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

import psycopg
from conftest import Api, assert_problem
from nsched_engine.check import evaluate
from nsched_engine.check.checker import evaluate_schedule
from nsched_engine.problem.validate import parse_problem
from nsched_engine.solve import SolveOptions, solve
from psycopg.types.json import Jsonb
from wardkit import OFF, A, N

from nsched_api import admin
from nsched_api.db import Database
from nsched_api.domain.joint_snapshot import (
    build_fortnight_joint_snapshot,
    build_joint_snapshot,
)
from nsched_api.domain.snapshot import build as build_snapshot
from nsched_api.domain.workbench import (
    HISTORICAL_NIGHT_UNVERIFIED_LABEL,
    HISTORICAL_NIGHT_UNVERIFIED_RULE_ID,
)

OFF_CODE = OFF["code"]
WEEK1_DATES = [f"2026-12-{d:02d}" for d in range(7, 14)]
WEEK2_DATES = [f"2026-12-{d:02d}" for d in range(14, 21)]
WEEK3_DATES = [f"2026-12-{d:02d}" for d in range(21, 28)]

SHIFT_EV = {
    "code": "EV",
    "display_name": "中晚班",
    "state": "work",
    "segments": [{"start": "16:00", "end": "23:00"}],
    "paid_minutes": 420,
    "is_night": False,
    "tags": ["day"],
    "counts_as_work_day": True,
    "counts_as_rest_day": False,
    "color": "#f59e0b",
}

SHIFT_H6 = {
    "code": "H6",
    "display_name": "6小时短班",
    "state": "work",
    "segments": [{"start": "08:00", "end": "14:00"}],
    "paid_minutes": 360,
    "is_night": False,
    "tags": ["day"],
    "counts_as_work_day": True,
    "counts_as_rest_day": False,
    "color": "#10b981",
}

SHIFT_P_LATE = {
    "code": "P",
    "display_name": "晚间白班P",
    "state": "work",
    "segments": [{"start": "15:00", "end": "23:00"}],
    "paid_minutes": 480,
    "is_night": False,
    "tags": ["day"],
    "counts_as_work_day": True,
    "counts_as_rest_day": False,
    "color": "#6366f1",
}

SHIFT_L11 = {
    "code": "L11",
    "display_name": "11点班",
    "state": "work",
    "segments": [{"start": "11:00", "end": "19:00"}],
    "paid_minutes": 480,
    "is_night": False,
    "tags": ["day"],
    "counts_as_work_day": True,
    "counts_as_rest_day": False,
    "color": "#14b8a6",
}


def _setup_org(
    owner: psycopg.Connection, client: Any, name: str, *, include_ward_c: bool = False
) -> dict[str, Any]:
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

    env: dict[str, Any] = {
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
    if include_ward_c:
        wc = admin.create_ward(owner, t, "WC", "病房C", [campus], department_id=dept)
        hc_id = admin.create_user(owner, t, "C区护长", "head_nurse", [wc])
        env["wc"] = wc
        env["hc_id"] = hc_id
        env["hc"] = Api(client, admin.issue_token(owner, hc_id))
    return env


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
            "rules": [{"rule": rule, "meta": {"reason": "R8-A测试规则"}} for rule in rules],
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
# 1. [P0-1] Multiple In-Period Unknown Shifts Cannot Escape Counterfactual Check
# ---------------------------------------------------------------------------


def test_r8a_p0_1_multiple_in_period_unknown_shifts_cannot_escape_monthly_cap(
    owner: psycopg.Connection, client: Any
) -> None:
    """3 night_status='unknown' work shifts under monthly_night_max=1, night_interval_hours=12
    MUST fail closed in /validate, /publish, AND /rosters/cell-candidates, while an unrelated
    nurse with 1 unknown (within cap) is NOT flagged."""
    env = _setup_org(owner, client, "r8a-p01-multi-unknown")
    wa = env["wa"]
    ha, nd = env["ha"], env["nd"]

    for sh in (A, N, OFF, SHIFT_EV):
        _add_shift(ha, wa, sh)
    s_a1 = _add_staff(ha, wa, "A1", "EA01", "甲护士")
    s_c1 = _add_staff(ha, wa, "C1", "EC01", "丙护士")
    # Interval=12h so Mon/Wed/Fri (41h apart) do NOT trigger interval; ONLY cap=1 fires!
    _set_gov(nd, wa, monthly_night_max=1, night_interval_hours=12, consecutive_night_max=5)

    p1 = _add_period(ha, wa, WEEK1_DATES[0], WEEK1_DATES[-1])
    cells = {
        "A1": ["EV", OFF_CODE, "EV", OFF_CODE, "EV", OFF_CODE, OFF_CODE],
        "C1": ["EV", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE],
    }
    r_seed = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters", {"expected_version": 0, "cells": cells}
    )
    assert r_seed.status_code == 201, r_seed.text

    assigns: list[dict[str, Any]] = []
    for scode, sid, row in (("A1", s_a1["id"], cells["A1"]), ("C1", s_c1["id"], cells["C1"])):
        for day_iso, code in zip(WEEK1_DATES, row, strict=True):
            item: dict[str, Any] = {
                "assignment_id": str(uuid.uuid4()),
                "staff": scode,
                "staff_id": sid,
                "date": day_iso,
                "slot": "primary",
                "shift_code": code,
                "segments": [{"start": "16:00", "end": "23:00", "day_offset": 0}]
                if code == "EV"
                else [],
                "paid_minutes": 420 if code == "EV" else 0,
                "service_scope": {"level": "ward", "id": str(wa)},
                "source": "manual",
            }
            if code == "EV":
                item["night_status"] = "unknown"
            else:
                item["is_night"] = False
            assigns.append(item)

    owner.execute(
        "UPDATE roster_version SET assignments = %s, hard_violations = 0, publishable = true "
        "WHERE period_id = %s AND version = 1",
        (Jsonb(assigns), uuid.UUID(p1["id"])),
    )
    owner.commit()

    # (1) /validate MUST reject with HISTORICAL_NIGHT_STATUS_UNVERIFIED ONLY for A1, NOT C1!
    r_val = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/validate",
        {"base_version": 1, "cells": cells},
    )
    assert r_val.status_code == 200, r_val.text
    vbody = r_val.json()
    assert vbody["hard_violations"] >= 1, f"Expected fail-closed rejection, got: {vbody}"
    unv_viols = [
        v for v in vbody["violations"] if v["rule_id"] == HISTORICAL_NIGHT_UNVERIFIED_RULE_ID
    ]
    assert len(unv_viols) == 3, f"Expected all 3 A1 unknowns flagged, got: {unv_viols}"
    assert {v["staff"] for v in unv_viols} == {"A1"}, (
        f"Unrelated nurse C1 MUST NOT be flagged: {unv_viols}"
    )

    # (2) /publish MUST REJECT with PUBLISH_BLOCKED containing HISTORICAL_NIGHT_STATUS_UNVERIFIED!
    r_pub = ha.post(f"/wards/{wa}/periods/{p1['id']}/publish", {"expected_version": 1})
    pub_err = assert_problem(r_pub, 422, "PUBLISH_BLOCKED")
    assert any(
        e.get("rule_id") == HISTORICAL_NIGHT_UNVERIFIED_RULE_ID
        for e in (pub_err.get("errors") or [])
    ), pub_err

    # (3) /rosters/cell-candidates for A1 on an unrelated day (Tue) MUST REJECT with unverified!
    r_cc = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/cell-candidates",
        {"base_version": 1, "staff": "A1", "date": WEEK1_DATES[1]},
    )
    assert r_cc.status_code == 200, r_cc.text
    cc_opts = {o["shift_code"]: o for o in r_cc.json()["options"]}
    assert cc_opts["A"]["compliant"] is False, cc_opts["A"]
    assert HISTORICAL_NIGHT_UNVERIFIED_LABEL in cc_opts["A"]["reasons"], cc_opts["A"]

    # Negative control on C1: only 1 unknown (within cap=1) -> A is compliant!
    r_cc_c1 = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/cell-candidates",
        {"base_version": 1, "staff": "C1", "date": WEEK1_DATES[1]},
    )
    assert r_cc_c1.status_code == 200, r_cc_c1.text
    cc_c1_opts = {o["shift_code"]: o for o in r_cc_c1.json()["options"]}
    assert cc_c1_opts["A"]["compliant"] is True, cc_c1_opts["A"]


def test_r8a_p0_1_negative_control_single_unknown_within_cap_allows_other_nurse_edit(
    owner: psycopg.Connection, client: Any
) -> None:
    """When Nurse A1 has only 1 unknown shift under monthly_night_max=1 (no breach), editing
    Nurse B1 and publishing MUST succeed with 200."""
    env = _setup_org(owner, client, "r8a-p01-neg-ctrl")
    wa = env["wa"]
    ha, nd = env["ha"], env["nd"]

    for sh in (A, N, OFF, SHIFT_EV):
        _add_shift(ha, wa, sh)
    s_a1 = _add_staff(ha, wa, "A1", "EA01", "甲护士")
    s_b1 = _add_staff(ha, wa, "B1", "EB01", "乙护士")
    _set_gov(nd, wa, monthly_night_max=1, night_interval_hours=12, consecutive_night_max=5)

    p1 = _add_period(ha, wa, WEEK1_DATES[0], WEEK1_DATES[-1])
    cells = {
        "A1": ["EV", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE],
        "B1": [OFF_CODE] * 7,
    }
    r_seed = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters", {"expected_version": 0, "cells": cells}
    )
    assert r_seed.status_code == 201, r_seed.text

    assigns = []
    for scode, sid, row in (("A1", s_a1["id"], cells["A1"]), ("B1", s_b1["id"], cells["B1"])):
        for day_iso, code in zip(WEEK1_DATES, row, strict=True):
            item: dict[str, Any] = {
                "assignment_id": str(uuid.uuid4()),
                "staff": scode,
                "staff_id": sid,
                "date": day_iso,
                "slot": "primary",
                "shift_code": code,
                "segments": [{"start": "16:00", "end": "23:00", "day_offset": 0}]
                if code == "EV"
                else [],
                "paid_minutes": 420 if code == "EV" else 0,
                "service_scope": {"level": "ward", "id": str(wa)},
                "source": "manual",
            }
            if code == "EV":
                item["night_status"] = "unknown"
            else:
                item["is_night"] = False
            assigns.append(item)

    owner.execute(
        "UPDATE roster_version SET assignments = %s, hard_violations = 0, publishable = true "
        "WHERE period_id = %s AND version = 1",
        (Jsonb(assigns), uuid.UUID(p1["id"])),
    )
    owner.commit()

    # Edit B1 Mon OFF -> A via assignments payload keeping A1's unknown EV intact
    v1_assigns = ha.get(f"/wards/{wa}/periods/{p1['id']}/rosters/1").json()["assignments"]
    next_assigns = []
    for a in v1_assigns:
        cloned = {
            k: v
            for k, v in a.items()
            if k
            in ("assignment_id", "staff", "staff_id", "date", "slot", "shift_code", "service_scope")
        }
        if cloned["staff"] == "B1" and cloned["date"] == WEEK1_DATES[0]:
            cloned["shift_code"] = "A"
        next_assigns.append(cloned)

    r_save = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters",
        {"expected_version": 1, "assignments": next_assigns},
    )
    assert r_save.status_code == 201, r_save.text
    assert r_save.json()["hard_violations"] == 0, r_save.json()

    r_pub = ha.post(f"/wards/{wa}/periods/{p1['id']}/publish", {"expected_version": 2})
    assert r_pub.status_code == 200, r_pub.text


# ---------------------------------------------------------------------------
# 2. [P0-2] Cross-Week Historical Frozen paid_minutes & Frozen segments
# ---------------------------------------------------------------------------


def test_r8a_p0_2a_historical_frozen_paid_minutes_preserved_t06_rolling_all_modes(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """Sunday frozen night N (paid_minutes=600, 10h) mutated to day (480); hard T06 rolling
    2-day max 16h (960 min) MUST reject Monday A (480 -> 1080 > 960) and allow Monday H6
    (360 -> 960 <= 960) across single-ward, joint 7-day, AND joint 14-day."""
    env = _setup_org(owner, client, "r8a-p02a-paid-minutes")
    wa, wb, dept, tenant = env["wa"], env["wb"], env["dept"], env["tenant"]
    ha, hb = env["ha"], env["hb"]

    shift_n_10h = {
        "code": "N",
        "display_name": "大夜10h",
        "state": "work",
        "segments": [{"start": "22:00", "end": "08:00"}],
        "paid_minutes": 600,
        "is_night": True,
        "tags": ["night"],
        "counts_as_work_day": True,
        "counts_as_rest_day": False,
        "color": "#1e3a8a",
    }
    n_row = _add_shift(ha, wa, shift_n_10h)
    for sh in (A, OFF, SHIFT_H6):
        _add_shift(ha, wa, sh)
    for sh in (A, OFF, SHIFT_H6):
        _add_shift(hb, wb, sh)

    _add_staff(ha, wa, "A1", "EA01", "甲护士")
    _add_staff(hb, wb, "B1", "EB01", "乙护士")

    # Week 1: publish A1 with Sunday N (frozen paid_minutes=600, is_night=True, 22:00-08:00)
    p1_a = _add_period(ha, wa, WEEK1_DATES[0], WEEK1_DATES[-1])
    w1_cells = {"A1": [OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, "N"]}
    r_v1 = ha.post(
        f"/wards/{wa}/periods/{p1_a['id']}/rosters",
        {"expected_version": 0, "cells": w1_cells},
    )
    assert r_v1.status_code == 201, r_v1.text
    assert (
        ha.post(f"/wards/{wa}/periods/{p1_a['id']}/publish", {"expected_version": 1}).status_code
        == 200
    )

    # Mutate live template N -> day (is_night=False, 08:00-16:00, paid_minutes=480)
    r_mut = ha.patch(
        f"/wards/{wa}/shift-types/{n_row['id']}",
        {
            "expected_version": n_row["version"],
            "is_night": False,
            "tags": ["day"],
            "segments": [{"start": "08:00", "end": "16:00"}],
            "paid_minutes": 480,
        },
    )
    assert r_mut.status_code == 200, r_mut.text

    # Add hard T06 rolling 2-day max 960 min (16h)
    _set_rules(
        ha,
        wa,
        [
            {
                "id": "rolling-2d-max-16h",
                "template": "T06",
                "priority": "hard",
                "business_label": "连续2日工时上限16小时",
                "params": {
                    "basis": "minutes",
                    "shifts": {"states": ["work"]},
                    "window": "rolling",
                    "window_days": 2,
                    "max": 960,
                },
            }
        ],
    )

    p2_a = _add_period(ha, wa, WEEK2_DATES[0], WEEK2_DATES[-1])
    p3_a = _add_period(ha, wa, WEEK3_DATES[0], WEEK3_DATES[-1])
    p2_b = _add_period(hb, wb, WEEK2_DATES[0], WEEK2_DATES[-1])
    p3_b = _add_period(hb, wb, WEEK3_DATES[0], WEEK3_DATES[-1])

    # (1) Single-ward HTTP /validate
    r_bad = ha.post(
        f"/wards/{wa}/periods/{p2_a['id']}/rosters/validate",
        {
            "base_version": 0,
            "cells": {"A1": ["A", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE]},
        },
    )
    assert r_bad.status_code == 200, r_bad.text
    assert r_bad.json()["hard_violations"] >= 1, (
        f"Single-ward Monday 8h after Sunday 10h MUST violate 16h rolling cap: {r_bad.json()}"
    )
    r_ok = ha.post(
        f"/wards/{wa}/periods/{p2_a['id']}/rosters/validate",
        {
            "base_version": 0,
            "cells": {"A1": ["H6", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE]},
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["hard_violations"] == 0, r_ok.json()

    # (2) Single-ward, Joint 7-day, AND Joint 14-day snapshots + checker + solver
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx(
            tenant,
            read_ward_ids=[wa, wb],
            write_ward_ids=[wa, wb],
            read_department_ids=[dept],
            write_department_ids=[dept],
            actor_role="dept_head_nurse",
        ) as conn:
            p2_a_row = conn.execute(
                "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p2_a["id"]),)
            ).fetchone()
            assert p2_a_row is not None
            single_snap = build_snapshot(conn, wa, p2_a_row)
            jsnap_7 = build_joint_snapshot(
                conn,
                tenant_id=tenant,
                department_id=dept,
                ward_period_pairs=[
                    (wa, uuid.UUID(p2_a["id"])),
                    (wb, uuid.UUID(p2_b["id"])),
                ],
                department_load_balance_enabled=False,
            )
            jsnap_14 = build_fortnight_joint_snapshot(
                conn,
                tenant_id=tenant,
                department_id=dept,
                fortnight_wards=[
                    (wa, uuid.UUID(p2_a["id"]), uuid.UUID(p3_a["id"])),
                    (wb, uuid.UUID(p2_b["id"]), uuid.UUID(p3_b["id"])),
                ],
                department_load_balance_enabled=False,
            )
    finally:
        db.close()

    for mode_name, raw_prob, staff_key, is_joint in (
        ("single", single_snap.problem, "A1", False),
        ("joint-7d", jsnap_7.problem, "A1", True),
        ("joint-14d", jsnap_14.problem, "A1", True),
    ):
        parsed = parse_problem(raw_prob)
        assert parsed.problem is not None, f"{mode_name}: {parsed.issues}"
        prob = parsed.problem
        dates = [
            date.fromisoformat(d)
            for d in (WEEK2_DATES if mode_name != "joint-14d" else WEEK2_DATES + WEEK3_DATES)
        ]
        # Verify Monday A (480) violates rolling-2d-max-16h
        roster_bad: dict[tuple[str, date], str] = {}
        roster_ok: dict[tuple[str, date], str] = {}
        for d in dates:
            roster_bad[(staff_key, d)] = "A" if d == dates[0] else OFF_CODE
            roster_ok[(staff_key, d)] = "H6" if d == dates[0] else OFF_CODE
            if is_joint:
                roster_bad[("B1", d)] = OFF_CODE
                roster_ok[("B1", d)] = OFF_CODE
        ev_bad = evaluate_schedule(prob, roster_bad) if is_joint else evaluate(prob, roster_bad)
        assert any("rolling-2d-max-16h" in v.rule_id for v in ev_bad.violations), (
            f"{mode_name}: expected rolling-2d-max-16h violation for 10h+8h>16h, "
            f"got {ev_bad.violations}"
        )
        ev_ok = evaluate_schedule(prob, roster_ok) if is_joint else evaluate(prob, roster_ok)
        assert not any("rolling-2d-max-16h" in v.rule_id for v in ev_ok.violations), (
            f"{mode_name}: 10h+6h<=16h should pass, got {ev_ok.violations}"
        )
        sol = solve(prob, SolveOptions(time_limit_s=5.0))
        assert sol.roster is not None, f"{mode_name}: infeasible"
        for (_s, _d), sc in sol.roster.items():
            assert not sc.startswith("HN"), (
                f"{mode_name}: historical alias {sc} assigned on horizon"
            )


def test_r8a_p0_2b_historical_segment_only_mutation_same_is_night_t05_min_rest_all_modes(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """Sunday frozen day shift P (15:00-23:00, is_night=False) mutated to 08:00-16:00 (still
    is_night=False!); hard T05 min_rest=12h MUST reject Monday A (08:00-16:00, real rest 9h<12h)
    and allow Monday L11 (11:00-19:00, real rest 12h>=12h) across single-ward, joint 7d, & 14d."""
    env = _setup_org(owner, client, "r8a-p02b-seg-only")
    wa, wb, dept, tenant = env["wa"], env["wb"], env["dept"], env["tenant"]
    ha, hb = env["ha"], env["hb"]

    p_row = _add_shift(ha, wa, SHIFT_P_LATE)
    for sh in (A, OFF, SHIFT_L11):
        _add_shift(ha, wa, sh)
    for sh in (A, OFF, SHIFT_L11):
        _add_shift(hb, wb, sh)

    _add_staff(ha, wa, "A1", "EA01", "甲护士")
    _add_staff(hb, wb, "B1", "EB01", "乙护士")

    # Week 1: publish A1 with Sunday P (frozen 15:00-23:00, is_night=False)
    p1_a = _add_period(ha, wa, WEEK1_DATES[0], WEEK1_DATES[-1])
    r_v1 = ha.post(
        f"/wards/{wa}/periods/{p1_a['id']}/rosters",
        {"expected_version": 0, "cells": {"A1": [OFF_CODE] * 6 + ["P"]}},
    )
    assert r_v1.status_code == 201, r_v1.text
    assert (
        ha.post(f"/wards/{wa}/periods/{p1_a['id']}/publish", {"expected_version": 1}).status_code
        == 200
    )

    # Mutate live template P -> 08:00-16:00 (STILL is_night=False, STILL paid_minutes=480!)
    r_mut = ha.patch(
        f"/wards/{wa}/shift-types/{p_row['id']}",
        {
            "expected_version": p_row["version"],
            "segments": [{"start": "08:00", "end": "16:00"}],
        },
    )
    assert r_mut.status_code == 200, r_mut.text

    # Add hard T05 min_rest=12h
    _set_rules(
        ha,
        wa,
        [
            {
                "id": "min-rest-12h",
                "template": "T05",
                "priority": "hard",
                "business_label": "班次间隔至少12小时",
                "params": {"kind": "min_rest", "min_rest_hours": 12},
            }
        ],
    )

    p2_a = _add_period(ha, wa, WEEK2_DATES[0], WEEK2_DATES[-1])
    p3_a = _add_period(ha, wa, WEEK3_DATES[0], WEEK3_DATES[-1])
    p2_b = _add_period(hb, wb, WEEK2_DATES[0], WEEK2_DATES[-1])
    p3_b = _add_period(hb, wb, WEEK3_DATES[0], WEEK3_DATES[-1])

    # (1) Single-ward HTTP /validate & cell-candidates
    r_bad = ha.post(
        f"/wards/{wa}/periods/{p2_a['id']}/rosters/validate",
        {"base_version": 0, "cells": {"A1": ["A"] + [OFF_CODE] * 6}},
    )
    assert r_bad.status_code == 200, r_bad.text
    assert r_bad.json()["hard_violations"] >= 1, (
        f"Monday 08:00 after Sunday 23:00 (9h < 12h) MUST fail min_rest: {r_bad.json()}"
    )
    r_ok = ha.post(
        f"/wards/{wa}/periods/{p2_a['id']}/rosters/validate",
        {"base_version": 0, "cells": {"A1": ["L11"] + [OFF_CODE] * 6}},
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["hard_violations"] == 0, r_ok.json()

    r_cc = ha.post(
        f"/wards/{wa}/periods/{p2_a['id']}/rosters/cell-candidates",
        {"cells": {"A1": [OFF_CODE] * 7}, "staff": "A1", "date": WEEK2_DATES[0]},
    )
    assert r_cc.status_code == 200, r_cc.text
    cc_codes = {o["shift_code"]: o for o in r_cc.json()["options"]}
    assert not any(c.startswith("HD") for c in cc_codes), (
        f"HD alias leaked into options: {cc_codes}"
    )
    assert cc_codes["A"]["compliant"] is False, cc_codes["A"]
    assert cc_codes["L11"]["compliant"] is True, cc_codes["L11"]

    # (2) Single-ward, Joint 7-day, AND Joint 14-day snapshots + checker + solver
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx(
            tenant,
            read_ward_ids=[wa, wb],
            write_ward_ids=[wa, wb],
            read_department_ids=[dept],
            write_department_ids=[dept],
            actor_role="dept_head_nurse",
        ) as conn:
            p2_a_row = conn.execute(
                "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p2_a["id"]),)
            ).fetchone()
            assert p2_a_row is not None
            single_snap = build_snapshot(conn, wa, p2_a_row)
            jsnap_7 = build_joint_snapshot(
                conn,
                tenant_id=tenant,
                department_id=dept,
                ward_period_pairs=[
                    (wa, uuid.UUID(p2_a["id"])),
                    (wb, uuid.UUID(p2_b["id"])),
                ],
                department_load_balance_enabled=False,
            )
            jsnap_14 = build_fortnight_joint_snapshot(
                conn,
                tenant_id=tenant,
                department_id=dept,
                fortnight_wards=[
                    (wa, uuid.UUID(p2_a["id"]), uuid.UUID(p3_a["id"])),
                    (wb, uuid.UUID(p2_b["id"]), uuid.UUID(p3_b["id"])),
                ],
                department_load_balance_enabled=False,
            )
    finally:
        db.close()

    for mode_name, raw_prob, is_joint in (
        ("single", single_snap.problem, False),
        ("joint-7d", jsnap_7.problem, True),
        ("joint-14d", jsnap_14.problem, True),
    ):
        parsed = parse_problem(raw_prob)
        assert parsed.problem is not None, f"{mode_name}: {parsed.issues}"
        prob = parsed.problem
        dates = [
            date.fromisoformat(d)
            for d in (WEEK2_DATES if mode_name != "joint-14d" else WEEK2_DATES + WEEK3_DATES)
        ]
        roster_bad: dict[tuple[str, date], str] = {}
        roster_ok: dict[tuple[str, date], str] = {}
        for d in dates:
            roster_bad[("A1", d)] = "A" if d == dates[0] else OFF_CODE
            roster_ok[("A1", d)] = "L11" if d == dates[0] else OFF_CODE
            if is_joint:
                roster_bad[("B1", d)] = OFF_CODE
                roster_ok[("B1", d)] = OFF_CODE
        ev_bad = evaluate_schedule(prob, roster_bad) if is_joint else evaluate(prob, roster_bad)
        assert any("min-rest-12h" in v.rule_id for v in ev_bad.violations), (
            f"{mode_name}: expected min-rest-12h violation (9h<12h), got {ev_bad.violations}"
        )
        ev_ok = evaluate_schedule(prob, roster_ok) if is_joint else evaluate(prob, roster_ok)
        assert not any("min-rest-12h" in v.rule_id for v in ev_ok.violations), (
            f"{mode_name}: 12h rest should pass, got {ev_ok.violations}"
        )
        sol = solve(prob, SolveOptions(time_limit_s=5.0))
        assert sol.roster is not None, f"{mode_name}: infeasible"
        for (_s, _d), sc in sol.roster.items():
            assert not sc.startswith("HD"), (
                f"{mode_name}: historical alias {sc} assigned on horizon"
            )


# ---------------------------------------------------------------------------
# 3. [P0-3 E2E] Third-Ward Independent Night Survives Exact A/B Mirror Dedup
# ---------------------------------------------------------------------------


def test_r8a_p0_3_third_ward_independent_night_survives_ab_mirror_dedup_e2e(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """When Ward A and Ward B share an exact mirror on 2026-12-20 AND Ward C publishes an
    independent N on 2026-12-20, BOTH B and A MUST keep Ward C's independent night and REJECT
    (/validate + /publish), AND joint_snapshot MUST preserve Ward C's independent night too!
    Without Ward C, the exact A/B mirror passes on BOTH wards with monthly count = 1."""
    env = _setup_org(owner, client, "r8a-p03-third-ward", include_ward_c=True)
    wa, wb, wc, dept, tenant = env["wa"], env["wb"], env["wc"], env["dept"], env["tenant"]
    ha, hb, hc, dh, nd = env["ha"], env["hb"], env["hc"], env["dh"], env["nd"]

    for api, wid in ((ha, wa), (hb, wb), (hc, wc)):
        for sh in (A, N, OFF):
            _add_shift(api, wid, sh)
        _set_gov(nd, wid, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=3)

    s_a1 = _add_staff(ha, wa, "A1", "EA01", "甲护士")
    s_b1 = _add_staff(hb, wb, "B1", "EB01", "乙护士")
    s_c1 = _add_staff(hc, wc, "C1", "EC01", "丙护士")
    _grant_support(dh, dept, s_a1["id"], wa, wb)
    _grant_support(dh, dept, s_a1["id"], wa, wc)

    pa2 = _add_period(ha, wa, WEEK2_DATES[0], WEEK2_DATES[-1])
    pb2 = _add_period(hb, wb, WEEK2_DATES[0], WEEK2_DATES[-1])
    pc2 = _add_period(hc, wc, WEEK2_DATES[0], WEEK2_DATES[-1])
    target_day = "2026-12-20"
    n_segs = [{"start": "22:00", "end": "06:00", "day_offset": 0}]

    # Helper to seed Ward A float-out N -> WB on target_day
    wa_cells = {"A1": ["N" if d == target_day else OFF_CODE for d in WEEK2_DATES]}
    wa_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "A1",
            "staff_id": s_a1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": "N" if d == target_day else OFF_CODE,
            "is_night": d == target_day,
            "segments": n_segs if d == target_day else [],
            "paid_minutes": 480 if d == target_day else 0,
            "service_scope": {"level": "ward", "id": str(wb if d == target_day else wa)},
            "source": "joint_solve",
        }
        for d in WEEK2_DATES
    ]
    assert (
        ha.post(
            f"/wards/{wa}/periods/{pa2['id']}/rosters", {"expected_version": 0, "cells": wa_cells}
        ).status_code
        == 201
    )
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wa_assigns), uuid.UUID(pa2["id"])),
    )
    owner.commit()

    # Helper to seed Ward B incoming external support N from WA on target_day
    wb_cells = {"B1": [OFF_CODE] * 7}
    wb_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "B1",
            "staff_id": s_b1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": OFF_CODE,
            "is_night": False,
            "segments": [],
            "paid_minutes": 0,
            "service_scope": {"level": "ward", "id": str(wb)},
            "source": "joint_solve",
        }
        for d in WEEK2_DATES
    ] + [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "A1",
            "staff_id": s_a1["id"],
            "home_ward_id": str(wa),
            "is_external_support": True,
            "date": target_day,
            "slot": "primary",
            "shift_code": "N",
            "is_night": True,
            "segments": n_segs,
            "paid_minutes": 480,
            "service_scope": {"level": "ward", "id": str(wb)},
            "source": "joint_solve",
        }
    ]
    assert (
        hb.post(
            f"/wards/{wb}/periods/{pb2['id']}/rosters", {"expected_version": 0, "cells": wb_cells}
        ).status_code
        == 201
    )
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wb_assigns), uuid.UUID(pb2["id"])),
    )
    owner.commit()

    # Negative control FIRST (before Ward C publishes): A publishes -> B validates & publishes 200!
    assert (
        ha.post(f"/wards/{wa}/periods/{pa2['id']}/publish", {"expected_version": 1}).status_code
        == 200
    )
    r_b_val_ok = hb.post(
        f"/wards/{wb}/periods/{pb2['id']}/rosters/validate",
        {"base_version": 1, "cells": wb_cells},
    )
    assert r_b_val_ok.status_code == 200, r_b_val_ok.text
    assert r_b_val_ok.json()["hard_violations"] == 0, r_b_val_ok.json()
    assert (
        hb.post(f"/wards/{wb}/periods/{pb2['id']}/publish", {"expected_version": 1}).status_code
        == 200
    )

    # Symmetric negative control: A re-validates after B published -> still 0 violations (count=1)!
    r_a_val_ok = ha.post(
        f"/wards/{wa}/periods/{pa2['id']}/rosters/validate",
        {"base_version": 1, "cells": wa_cells},
    )
    assert r_a_val_ok.status_code == 200, r_a_val_ok.text
    assert r_a_val_ok.json()["hard_violations"] == 0, r_a_val_ok.json()

    # Now seed & publish Ward C with an INDEPENDENT N for A1 on the exact same date 2026-12-20!
    wc_cells = {"C1": [OFF_CODE] * 7}
    wc_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "C1",
            "staff_id": s_c1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": OFF_CODE,
            "is_night": False,
            "segments": [],
            "paid_minutes": 0,
            "service_scope": {"level": "ward", "id": str(wc)},
            "source": "joint_solve",
        }
        for d in WEEK2_DATES
    ] + [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "A1",
            "staff_id": s_a1["id"],
            "home_ward_id": str(wa),
            "is_external_support": True,
            "date": target_day,
            "slot": "primary",
            "shift_code": "N",
            "is_night": True,
            "segments": n_segs,
            "paid_minutes": 480,
            "service_scope": {"level": "ward", "id": str(wc)},
            "source": "joint_solve",
        }
    ]
    assert (
        hc.post(
            f"/wards/{wc}/periods/{pc2['id']}/rosters", {"expected_version": 0, "cells": wc_cells}
        ).status_code
        == 201
    )
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wc_assigns), uuid.UUID(pc2["id"])),
    )
    # Mark Ward C as published directly (simulating concurrent/independent publish on WC)
    owner.execute(
        "UPDATE schedule_period SET published_version = 1 WHERE id = %s",
        (uuid.UUID(pc2["id"]),),
    )
    # Reset Ward B published_version = NULL to test B validating & publishing while A + C published
    owner.execute(
        "UPDATE schedule_period SET published_version = NULL WHERE id = %s",
        (uuid.UUID(pb2["id"]),),
    )
    owner.commit()

    # (1) Ward B removes A's exact mirror, KEEPS C's independent N -> B /validate & /publish REJECT!
    r_b_val = hb.post(
        f"/wards/{wb}/periods/{pb2['id']}/rosters/validate",
        {"base_version": 1, "cells": wb_cells},
    )
    assert r_b_val.status_code == 200, r_b_val.text
    assert r_b_val.json()["hard_violations"] >= 1, (
        f"Host Ward B MUST keep Ward C's independent N and reject: {r_b_val.json()}"
    )
    r_b_pub = hb.post(f"/wards/{wb}/periods/{pb2['id']}/publish", {"expected_version": 1})
    assert_problem(r_b_pub, 422, "PUBLISH_BLOCKED")

    # (2) Symmetric: restore Ward B published, reset Ward A unpublished -> A validates & publishes!
    owner.execute(
        "UPDATE schedule_period SET published_version = 1 WHERE id = %s", (uuid.UUID(pb2["id"]),)
    )
    owner.execute(
        "UPDATE schedule_period SET published_version = NULL WHERE id = %s", (uuid.UUID(pa2["id"]),)
    )
    owner.commit()

    r_a_val = ha.post(
        f"/wards/{wa}/periods/{pa2['id']}/rosters/validate",
        {"base_version": 1, "cells": wa_cells},
    )
    assert r_a_val.status_code == 200, r_a_val.text
    assert r_a_val.json()["hard_violations"] >= 1, (
        f"Home Ward A MUST keep Ward C's independent N and reject: {r_a_val.json()}"
    )
    r_a_pub = ha.post(f"/wards/{wa}/periods/{pa2['id']}/publish", {"expected_version": 1})
    assert_problem(r_a_pub, 422, "PUBLISH_BLOCKED")

    # (3) Joint snapshot for Week 3 (WA + WB) while BOTH WB (mirror) AND WC (independent) published
    # on 2026-12-20: combined_external_nights MUST keep BOTH (2 distinct records for A1 on Dec 20)!
    owner.execute(
        "UPDATE schedule_period SET published_version = 1 WHERE id = %s", (uuid.UUID(pa2["id"]),)
    )
    owner.commit()
    pa3 = _add_period(ha, wa, WEEK3_DATES[0], WEEK3_DATES[-1])
    pb3 = _add_period(hb, wb, WEEK3_DATES[0], WEEK3_DATES[-1])
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx(
            tenant,
            read_ward_ids=[wa, wb, wc],
            write_ward_ids=[wa, wb, wc],
            read_department_ids=[dept],
            write_department_ids=[dept],
            actor_role="dept_head_nurse",
        ) as conn:
            jsnap = build_joint_snapshot(
                conn,
                tenant_id=tenant,
                department_id=dept,
                ward_period_pairs=[
                    (wa, uuid.UUID(pa3["id"])),
                    (wb, uuid.UUID(pb3["id"])),
                ],
                department_load_balance_enabled=False,
            )
    finally:
        db.close()
    a1_dec20_ext = [
        e
        for e in (jsnap.problem.get("history", {}).get("external_published_nights") or [])
        if e["staff_id"] == "A1" and e["date"] == target_day
    ]
    assert len(a1_dec20_ext) == 2, (
        f"Joint snapshot MUST preserve BOTH A/B mirror AND Ward C independent night, "
        f"got: {a1_dec20_ext}"
    )


def test_r8a_p0_3b_joint_snapshot_support_audit_preserves_third_ward_same_date(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """When day-only Home Ward A has no governance config and both Host Ward B and Third Ward C
    published independent external-support nights for A1 on the same date, joint_snapshot's
    published_support_staff_night_audit path MUST preserve BOTH (never drop Ward C by slot key)."""
    env = _setup_org(owner, client, "r8a-p03b-joint-sup-audit", include_ward_c=True)
    wa, wb, wc, dept, tenant = env["wa"], env["wb"], env["wc"], env["dept"], env["tenant"]
    ha, hb, hc, dh, nd = env["ha"], env["hb"], env["hc"], env["dh"], env["nd"]

    # Home Ward A is day-only with NO governance config; WB & WC have night shifts + governance
    for sh in (A, OFF):
        _add_shift(ha, wa, sh)
    for api, wid in ((hb, wb), (hc, wc)):
        for sh in (A, N, OFF):
            _add_shift(api, wid, sh)
        _set_gov(nd, wid, night_interval_hours=48, monthly_night_max=2, consecutive_night_max=3)

    s_a1 = _add_staff(ha, wa, "A1", "EA01", "甲护士")
    s_b1 = _add_staff(hb, wb, "B1", "EB01", "乙护士")
    s_c1 = _add_staff(hc, wc, "C1", "EC01", "丙护士")
    _grant_support(dh, dept, s_a1["id"], wa, wb)
    _grant_support(dh, dept, s_a1["id"], wa, wc)

    pb2 = _add_period(hb, wb, WEEK2_DATES[0], WEEK2_DATES[-1])
    pc2 = _add_period(hc, wc, WEEK2_DATES[0], WEEK2_DATES[-1])
    target_day = "2026-12-20"
    n_segs = [{"start": "22:00", "end": "06:00", "day_offset": 0}]

    for api, wid, pid, local_code, local_staff in (
        (hb, wb, pb2["id"], "B1", s_b1),
        (hc, wc, pc2["id"], "C1", s_c1),
    ):
        assert (
            api.post(
                f"/wards/{wid}/periods/{pid}/rosters",
                {"expected_version": 0, "cells": {local_code: [OFF_CODE] * 7}},
            ).status_code
            == 201
        )
        assigns = [
            {
                "assignment_id": str(uuid.uuid4()),
                "staff": local_code,
                "staff_id": local_staff["id"],
                "date": d,
                "slot": "primary",
                "shift_code": OFF_CODE,
                "is_night": False,
                "segments": [],
                "paid_minutes": 0,
                "service_scope": {"level": "ward", "id": str(wid)},
                "source": "joint_solve",
            }
            for d in WEEK2_DATES
        ] + [
            {
                "assignment_id": str(uuid.uuid4()),
                "staff": "A1",
                "staff_id": s_a1["id"],
                "home_ward_id": str(wa),
                "is_external_support": True,
                "date": target_day,
                "slot": "primary",
                "shift_code": "N",
                "is_night": True,
                "segments": n_segs,
                "paid_minutes": 480,
                "service_scope": {"level": "ward", "id": str(wid)},
                "source": "joint_solve",
            }
        ]
        owner.execute(
            "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
            "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
            (Jsonb(assigns), uuid.UUID(pid)),
        )
        owner.execute(
            "UPDATE schedule_period SET published_version = 1 WHERE id = %s",
            (uuid.UUID(pid),),
        )
    owner.commit()

    pa3 = _add_period(ha, wa, WEEK3_DATES[0], WEEK3_DATES[-1])
    pb3 = _add_period(hb, wb, WEEK3_DATES[0], WEEK3_DATES[-1])
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx(
            tenant,
            read_ward_ids=[wa, wb, wc],
            write_ward_ids=[wa, wb, wc],
            read_department_ids=[dept],
            write_department_ids=[dept],
            actor_role="dept_head_nurse",
        ) as conn:
            jsnap = build_joint_snapshot(
                conn,
                tenant_id=tenant,
                department_id=dept,
                ward_period_pairs=[
                    (wa, uuid.UUID(pa3["id"])),
                    (wb, uuid.UUID(pb3["id"])),
                ],
                department_load_balance_enabled=False,
            )
    finally:
        db.close()

    a1_dec20_ext = [
        e
        for e in (jsnap.problem.get("history", {}).get("external_published_nights") or [])
        if e["staff_id"] == "A1" and e["date"] == target_day
    ]
    assert len(a1_dec20_ext) == 2, (
        f"Joint snapshot support audit MUST keep BOTH WB and WC nights on {target_day}, "
        f"got: {a1_dec20_ext}"
    )


# ---------------------------------------------------------------------------
# 4. [P1-1] Bidirectional Cross-Ward Consistency Guard (Manual Save + Change Requests)
# ---------------------------------------------------------------------------


def test_r8a_p1_1a_reverse_direction_host_ward_b_external_support_guard(
    owner: psycopg.Connection, client: Any
) -> None:
    """Host Ward B cannot unilaterally omit or mutate an incoming external support assignment:
    - Host Ward B head_nurse -> 403 FORBIDDEN_SERVICE_SCOPE
    - dept_head_nurse while Home Ward A holds float-out -> 409 CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED
    - Keeping incoming external support intact while editing local B1 -> 201 OK."""
    env = _setup_org(owner, client, "r8a-p11a-reverse-guard")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh = env["ha"], env["hb"], env["dh"]

    for api, wid in ((ha, wa), (hb, wb)):
        for sh in (A, N, OFF):
            _add_shift(api, wid, sh)
    s_a1 = _add_staff(ha, wa, "A1", "EA01", "甲护士")
    s_b1 = _add_staff(hb, wb, "B1", "EB01", "乙护士")
    _grant_support(dh, dept, s_a1["id"], wa, wb)

    pa = _add_period(ha, wa, WEEK1_DATES[0], WEEK1_DATES[-1])
    pb = _add_period(hb, wb, WEEK1_DATES[0], WEEK1_DATES[-1])
    float_day = WEEK1_DATES[0]
    n_segs = [{"start": "22:00", "end": "06:00", "day_offset": 0}]

    # Seed Home Ward A with float-out N -> WB
    wa_cells = {"A1": ["N" if d == float_day else OFF_CODE for d in WEEK1_DATES]}
    wa_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "A1",
            "staff_id": s_a1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": "N" if d == float_day else OFF_CODE,
            "is_night": d == float_day,
            "segments": n_segs if d == float_day else [],
            "paid_minutes": 480 if d == float_day else 0,
            "service_scope": {"level": "ward", "id": str(wb if d == float_day else wa)},
            "source": "joint_solve",
        }
        for d in WEEK1_DATES
    ]
    assert (
        ha.post(
            f"/wards/{wa}/periods/{pa['id']}/rosters", {"expected_version": 0, "cells": wa_cells}
        ).status_code
        == 201
    )
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wa_assigns), uuid.UUID(pa["id"])),
    )

    # Seed Host Ward B with matching incoming external support row
    wb_cells = {"B1": [OFF_CODE] * 7}
    wb_local_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "B1",
            "staff_id": s_b1["id"],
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
    ]
    wb_ext_row = {
        "assignment_id": str(uuid.uuid4()),
        "staff": "A1",
        "staff_id": s_a1["id"],
        "home_ward_id": str(wa),
        "is_external_support": True,
        "date": float_day,
        "slot": "primary",
        "shift_code": "N",
        "is_night": True,
        "segments": n_segs,
        "paid_minutes": 480,
        "service_scope": {"level": "ward", "id": str(wb)},
        "source": "joint_solve",
    }
    assert (
        hb.post(
            f"/wards/{wb}/periods/{pb['id']}/rosters", {"expected_version": 0, "cells": wb_cells}
        ).status_code
        == 201
    )
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wb_local_assigns + [wb_ext_row]), uuid.UUID(pb["id"])),
    )
    owner.commit()

    payload_without_ext = [
        {
            "assignment_id": a["assignment_id"],
            "staff": a["staff"],
            "staff_id": a["staff_id"],
            "date": a["date"],
            "slot": a["slot"],
            "shift_code": a["shift_code"],
            "service_scope": a["service_scope"],
        }
        for a in wb_local_assigns
    ]

    # (1) Host Ward B head_nurse omitting incoming external support -> 403 FORBIDDEN_SERVICE_SCOPE
    r_hb_drop = hb.post(
        f"/wards/{wb}/periods/{pb['id']}/rosters",
        {"expected_version": 1, "assignments": payload_without_ext},
    )
    assert_problem(r_hb_drop, 403, "FORBIDDEN_SERVICE_SCOPE")

    # (2) dept_head_nurse omitting incoming external support while Home Ward A still holds float-out
    # -> 409 CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED
    r_dh_drop = dh.post(
        f"/wards/{wb}/periods/{pb['id']}/rosters",
        {"expected_version": 1, "assignments": payload_without_ext},
    )
    assert_problem(r_dh_drop, 409, "CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED")

    # (3) Negative control: keeping incoming external support intact while editing local B1 -> 201!
    payload_keep_ext = [dict(a) for a in payload_without_ext]
    payload_keep_ext[1]["shift_code"] = "A"
    payload_keep_ext.append(
        {
            "assignment_id": wb_ext_row["assignment_id"],
            "staff": wb_ext_row["staff"],
            "staff_id": wb_ext_row["staff_id"],
            "home_ward_id": wb_ext_row["home_ward_id"],
            "is_external_support": True,
            "date": wb_ext_row["date"],
            "slot": wb_ext_row["slot"],
            "shift_code": wb_ext_row["shift_code"],
            "service_scope": wb_ext_row["service_scope"],
        }
    )
    r_ok = hb.post(
        f"/wards/{wb}/periods/{pb['id']}/rosters",
        {"expected_version": 1, "assignments": payload_keep_ext},
    )
    assert r_ok.status_code == 201, r_ok.text


def test_r8a_p1_1b_change_request_float_out_guard_submit_and_approve(
    owner: psycopg.Connection, client: Any
) -> None:
    """Formal change requests (submit AND transactional approve-apply) targeting a float-out cell
    on Ward A MUST be rejected (403/409), leaving published roster & both wards intact, while a
    normal change request swapping two non-float-out local nurses succeeds."""
    env = _setup_org(owner, client, "r8a-p11b-cr-guard")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh = env["ha"], env["hb"], env["dh"]

    for api, wid in ((ha, wa), (hb, wb)):
        for sh in (A, N, OFF):
            _add_shift(api, wid, sh)
    s_a1 = _add_staff(ha, wa, "A1", "EA01", "甲护士")
    s_a2 = _add_staff(ha, wa, "A2", "EA02", "甲二护士")
    s_a3 = _add_staff(ha, wa, "A3", "EA03", "甲三护士")
    s_b1 = _add_staff(hb, wb, "B1", "EB01", "乙护士")
    _grant_support(dh, dept, s_a1["id"], wa, wb)

    pa = _add_period(ha, wa, WEEK1_DATES[0], WEEK1_DATES[-1])
    pb = _add_period(hb, wb, WEEK1_DATES[0], WEEK1_DATES[-1])
    float_day = WEEK1_DATES[0]
    n_segs = [{"start": "22:00", "end": "06:00", "day_offset": 0}]
    a_segs = [{"start": "08:00", "end": "16:00", "day_offset": 0}]

    wa_cells = {
        "A1": ["N" if d == float_day else OFF_CODE for d in WEEK1_DATES],
        "A2": ["A" if d == WEEK1_DATES[1] else OFF_CODE for d in WEEK1_DATES],
        "A3": [OFF_CODE] * 7,
    }
    wa_assigns = []
    for scode, sid, row in (
        ("A1", s_a1["id"], wa_cells["A1"]),
        ("A2", s_a2["id"], wa_cells["A2"]),
        ("A3", s_a3["id"], wa_cells["A3"]),
    ):
        for d, code in zip(WEEK1_DATES, row, strict=True):
            is_fo = scode == "A1" and d == float_day
            wa_assigns.append(
                {
                    "assignment_id": str(uuid.uuid4()),
                    "staff": scode,
                    "staff_id": sid,
                    "date": d,
                    "slot": "primary",
                    "shift_code": code,
                    "is_night": code == "N",
                    "segments": n_segs if code == "N" else (a_segs if code == "A" else []),
                    "paid_minutes": 480 if code in ("N", "A") else 0,
                    "service_scope": {"level": "ward", "id": str(wb if is_fo else wa)},
                    "source": "joint_solve",
                }
            )
    assert (
        ha.post(
            f"/wards/{wa}/periods/{pa['id']}/rosters", {"expected_version": 0, "cells": wa_cells}
        ).status_code
        == 201
    )
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wa_assigns), uuid.UUID(pa["id"])),
    )

    wb_cells = {"B1": [OFF_CODE] * 7}
    wb_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "B1",
            "staff_id": s_b1["id"],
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
            "staff": "A1",
            "staff_id": s_a1["id"],
            "home_ward_id": str(wa),
            "is_external_support": True,
            "date": float_day,
            "slot": "primary",
            "shift_code": "N",
            "is_night": True,
            "segments": n_segs,
            "paid_minutes": 480,
            "service_scope": {"level": "ward", "id": str(wb)},
            "source": "joint_solve",
        }
    ]
    assert (
        hb.post(
            f"/wards/{wb}/periods/{pb['id']}/rosters", {"expected_version": 0, "cells": wb_cells}
        ).status_code
        == 201
    )
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wb_assigns), uuid.UUID(pb["id"])),
    )
    owner.commit()
    assert (
        ha.post(f"/wards/{wa}/periods/{pa['id']}/publish", {"expected_version": 1}).status_code
        == 200
    )
    assert (
        hb.post(f"/wards/{wb}/periods/{pb['id']}/publish", {"expected_version": 1}).status_code
        == 200
    )

    # (1) Submitting a roster_change OR shift_swap targeting A1's float-out cell -> REJECTED!
    r_sub_rc = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/change-requests",
        {
            "request_type": "roster_change",
            "requester_staff_id": s_a1["id"],
            "target_date": float_day,
            "payload": {"shift_code": OFF_CODE, "slot": "primary"},
            "note": "尝试单侧撤销外派",
        },
    )
    assert r_sub_rc.status_code in (403, 409), r_sub_rc.text
    assert r_sub_rc.json()["code"] in (
        "FORBIDDEN_SERVICE_SCOPE",
        "CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED",
    )

    r_sub_sw = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/change-requests",
        {
            "request_type": "shift_swap",
            "requester_staff_id": s_a1["id"],
            "target_staff_id": s_a2["id"],
            "target_date": float_day,
            "payload": {},
            "note": "尝试换走外派班次",
        },
    )
    assert r_sub_sw.status_code in (403, 409), r_sub_sw.text
    assert r_sub_sw.json()["code"] in (
        "FORBIDDEN_SERVICE_SCOPE",
        "CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED",
    )

    # (2) Transactional approve boundary: seed a pending change request targeting A1 float-out
    # directly in DB and verify BOTH head_nurse (403) and dept_head_nurse (409) are blocked!
    cr_id = uuid.uuid4()
    owner.execute(
        """
        INSERT INTO schedule_change_request
            (id, tenant_id, ward_id, period_id, request_type, requester_staff_id,
             target_date, base_roster_version, payload, note, submitted_by)
        VALUES (%s, %s, %s, %s, 'roster_change', %s, %s, 1, %s, '直插测试', %s)
        """,
        (
            cr_id,
            env["tenant"],
            wa,
            uuid.UUID(pa["id"]),
            uuid.UUID(s_a1["id"]),
            date.fromisoformat(float_day),
            Jsonb({"shift_code": OFF_CODE, "slot": "primary"}),
            env["ha_id"],
        ),
    )
    owner.commit()

    r_app_ha = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/change-requests/{cr_id}/approve",
        {"expected_version": 1},
    )
    assert_problem(r_app_ha, 403, "FORBIDDEN_SERVICE_SCOPE")

    r_app_dh = dh.post(
        f"/wards/{wa}/periods/{pa['id']}/change-requests/{cr_id}/approve",
        {"expected_version": 1},
    )
    assert_problem(r_app_dh, 409, "CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED")

    # Verify published roster on WA is STILL v1 with A1 float-out intact!
    pa_after = ha.get(f"/wards/{wa}/periods/{pa['id']}").json()
    assert pa_after["published_version"] == 1
    assert pa_after["roster_version"] == 1

    # (3) Negative control: normal shift_swap between local non-float-out nurses A2 & A3 succeeds!
    r_ok_cr = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/change-requests",
        {
            "request_type": "shift_swap",
            "requester_staff_id": s_a2["id"],
            "target_staff_id": s_a3["id"],
            "target_date": WEEK1_DATES[1],
            "payload": {},
            "note": "本地正常换班",
        },
    )
    assert r_ok_cr.status_code == 201, r_ok_cr.text
    r_ok_app = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/change-requests/{r_ok_cr.json()['id']}/approve",
        {"expected_version": 1},
    )
    assert r_ok_app.status_code == 200, r_ok_app.text
    assert r_ok_app.json()["applied_roster_version"] == 2
    v2_a = ha.get(f"/wards/{wa}/periods/{pa['id']}/rosters/2").json()
    fo_a1 = [a for a in v2_a["assignments"] if a["staff"] == "A1" and a["date"] == float_day]
    assert len(fo_a1) == 1 and fo_a1[0]["service_scope"]["id"] == str(wb)


# ---------------------------------------------------------------------------
# 5. [P1-2] cell_candidates Preserves Parent night_status='unknown' on Same Code
# ---------------------------------------------------------------------------


def test_r8a_p1_2_cell_candidates_preserves_parent_unknown_when_reselecting_same_code(
    owner: psycopg.Connection, client: Any
) -> None:
    """Opening a cell with night_status='unknown' on a pregnant nurse and evaluating
    /rosters/cell-candidates MUST report compliant=False for the SAME existing shift code
    (matching /validate & /publish), while a known compliant day shift reports compliant=True."""
    env = _setup_org(owner, client, "r8a-p12-same-code-unknown")
    wa = env["wa"]
    ha, nd = env["ha"], env["nd"]

    for sh in (A, N, OFF, SHIFT_EV):
        _add_shift(ha, wa, sh)
    s_a1 = _add_staff(ha, wa, "A1", "EA01", "孕期甲护士")
    _set_gov(nd, wa, pregnancy_prohibition_enabled=True)
    r_preg = ha.post(
        f"/wards/{wa}/staff/{s_a1['id']}/pregnancy-lactation",
        {
            "status_type": "pregnancy",
            "start_date": "2026-12-01",
            "end_date": "2027-03-01",
        },
    )
    assert r_preg.status_code == 201, r_preg.text

    p1 = _add_period(ha, wa, WEEK1_DATES[0], WEEK1_DATES[-1])
    cells = {"A1": ["EV"] + [OFF_CODE] * 6}
    assert (
        ha.post(
            f"/wards/{wa}/periods/{p1['id']}/rosters", {"expected_version": 0, "cells": cells}
        ).status_code
        == 201
    )

    assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "A1",
            "staff_id": s_a1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": code,
            "segments": [{"start": "16:00", "end": "23:00", "day_offset": 0}]
            if code == "EV"
            else [],
            "paid_minutes": 420 if code == "EV" else 0,
            "service_scope": {"level": "ward", "id": str(wa)},
            "source": "manual",
            **({"night_status": "unknown"} if code == "EV" else {"is_night": False}),
        }
        for d, code in zip(WEEK1_DATES, cells["A1"], strict=True)
    ]
    owner.execute(
        "UPDATE roster_version SET assignments = %s, hard_violations = 0, publishable = true "
        "WHERE period_id = %s AND version = 1",
        (Jsonb(assigns), uuid.UUID(p1["id"])),
    )
    owner.commit()

    # /validate rejects v1 with HISTORICAL_NIGHT_STATUS_UNVERIFIED
    r_val = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/validate",
        {"base_version": 1, "cells": cells},
    )
    assert r_val.status_code == 200, r_val.text
    assert any(
        v["rule_id"] == HISTORICAL_NIGHT_UNVERIFIED_RULE_ID for v in r_val.json()["violations"]
    ), r_val.json()

    # (a) /rosters/cell-candidates via base_version for THAT exact unknown cell (A1, Mon)
    r_cc1 = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/cell-candidates",
        {"base_version": 1, "staff": "A1", "date": WEEK1_DATES[0]},
    )
    assert r_cc1.status_code == 200, r_cc1.text
    opts1 = {o["shift_code"]: o for o in r_cc1.json()["options"]}
    assert opts1["EV"]["compliant"] is False, (
        f"Re-selecting existing unknown shift EV MUST report compliant=False: {opts1['EV']}"
    )
    assert HISTORICAL_NIGHT_UNVERIFIED_LABEL in opts1["EV"]["reasons"], opts1["EV"]
    assert opts1["A"]["compliant"] is True, opts1["A"]
    assert opts1["N"]["compliant"] is False, opts1["N"]

    # (b) /rosters/cell-candidates via assignments payload + base_version=1 (matching UI roundtrip)
    v1_assigns = ha.get(f"/wards/{wa}/periods/{p1['id']}/rosters/1").json()["assignments"]
    ui_assigns = [
        {
            k: v
            for k, v in a.items()
            if k
            in ("assignment_id", "staff", "staff_id", "date", "slot", "shift_code", "service_scope")
        }
        for a in v1_assigns
    ]
    r_cc2 = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/cell-candidates",
        {"base_version": 1, "assignments": ui_assigns, "staff": "A1", "date": WEEK1_DATES[0]},
    )
    assert r_cc2.status_code == 200, r_cc2.text
    opts2 = {o["shift_code"]: o for o in r_cc2.json()["options"]}
    assert opts2["EV"]["compliant"] is False, opts2["EV"]
    assert HISTORICAL_NIGHT_UNVERIFIED_LABEL in opts2["EV"]["reasons"], opts2["EV"]
    assert opts2["A"]["compliant"] is True, opts2["A"]

    # (c) On a published period, base_version=0 + assignments still falls back to published_version
    # (matching /rosters/validate behavior).
    owner.execute(
        "UPDATE schedule_period SET published_version = 1 WHERE id = %s",
        (uuid.UUID(p1["id"]),),
    )
    owner.commit()
    r_cc3 = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/cell-candidates",
        {"base_version": 0, "assignments": ui_assigns, "staff": "A1", "date": WEEK1_DATES[0]},
    )
    assert r_cc3.status_code == 200, r_cc3.text
    opts3 = {o["shift_code"]: o for o in r_cc3.json()["options"]}
    assert opts3["EV"]["compliant"] is False, opts3["EV"]
    assert HISTORICAL_NIGHT_UNVERIFIED_LABEL in opts3["EV"]["reasons"], opts3["EV"]


def test_r8a_p0_2c_historical_rest_and_leave_never_become_work_and_archived_day_preserved(
    owner: psycopg.Connection, client: Any
) -> None:
    """Auditor regression (P0-2 edge cases):
    (a) Week-1 Sunday leave AL (state='leave', segments=[], paid_minutes=0) mutated live to work
        (15:00-23:00, 480m) stays leave (HR1.AL, state='leave', segments=[], paid_minutes=0,
        counts_as_work_day=False) and does NOT violate Mon 08:00 min-rest 12h or max_consecutive=1.
    (b) Week-1 Sunday rest R (state='rest', segments=[], paid_minutes=0) mutated live to work
        (08:00-16:00, 480m) stays rest (HR1.R, state='rest', segments=[], paid_minutes=0,
        counts_as_rest_day=True).
    (c) Week-1 Sunday leave AL2 (state='leave') archived after Week 1 stays non-work (HR1.AL2).
    (d) Archived Week-1 day work shift DOLD (08:00-18:00, 600m) is preserved as HD1.DOLD so
        rolling 2-day 16h cap still rejects Mon 8h work."""
    env = _setup_org(owner, client, "r8a-p02c-hist-rest-leave")
    wa = env["wa"]
    ha = env["ha"]

    shift_al = {
        "code": "AL",
        "display_name": "事假",
        "state": "leave",
        "counts_as_work_day": False,
        "counts_as_rest_day": False,
        "paid_minutes": 0,
        "segments": [],
        "tags": [],
    }
    shift_r = {
        "code": "R",
        "display_name": "周休",
        "state": "rest",
        "counts_as_work_day": False,
        "counts_as_rest_day": True,
        "paid_minutes": 0,
        "segments": [],
        "tags": [],
    }
    shift_al2 = {
        "code": "AL2",
        "display_name": "年休假",
        "state": "leave",
        "counts_as_work_day": False,
        "counts_as_rest_day": False,
        "paid_minutes": 0,
        "segments": [],
        "tags": [],
    }
    shift_d_old = {
        "code": "DOLD",
        "display_name": "旧十小时日班",
        "state": "work",
        "counts_as_work_day": True,
        "counts_as_rest_day": False,
        "paid_minutes": 600,
        "segments": [{"start": "08:00", "end": "18:00", "day_offset": 0}],
        "tags": ["day"],
    }
    for sh in (A, OFF, shift_al, shift_r, shift_al2, shift_d_old):
        _add_shift(ha, wa, sh)

    s_a1 = _add_staff(ha, wa, "A1", "EA01", "甲护士")
    s_a2 = _add_staff(ha, wa, "A2", "EA02", "乙护士")
    s_a3 = _add_staff(ha, wa, "A3", "EA03", "丙护士")
    s_a4 = _add_staff(ha, wa, "A4", "EA04", "丁护士")

    # Add hard rules:
    # (1) T05 min rest 12h between consecutive work shifts
    # (2) T06 rolling 2-day max 960 min (16h) across all work shifts
    # (3) T06 consecutive work days max 1 (so if Sun is mistakenly treated as work, Mon work fails!)
    _set_rules(
        ha,
        wa,
        [
            {
                "id": "r-min-rest-12h",
                "template": "T05",
                "priority": "hard",
                "business_label": "班间最少休息12小时",
                "params": {"kind": "min_rest", "min_rest_hours": 12},
            },
            {
                "id": "r-rolling-2d-16h",
                "template": "T06",
                "priority": "hard",
                "business_label": "滚动2天最多16小时",
                "params": {
                    "basis": "minutes",
                    "shifts": {"states": ["work"]},
                    "window": "rolling",
                    "window_days": 2,
                    "max": 960,
                },
            },
            {
                "id": "r-consec-work-max1",
                "template": "T06",
                "priority": "hard",
                "business_label": "连续上班不超过1天",
                "params": {
                    "basis": "work_days",
                    "window": "rolling",
                    "window_days": 2,
                    "max": 1,
                },
            },
        ],
    )

    # Week 1:
    # A1 Sun = AL (leave, 0m) -> later mutated live to work 15:00-23:00 (480m)
    # A2 Sun = R (rest, 0m) -> later mutated live to work 08:00-16:00 (480m)
    # A3 Sun = AL2 (leave, 0m) -> later archived
    # A4 Sun = DOLD (archived 10h day work, 600m)
    p1 = _add_period(ha, wa, WEEK1_DATES[0], WEEK1_DATES[-1])
    w1_cells = {
        "A1": [OFF_CODE] * 6 + ["AL"],
        "A2": [OFF_CODE] * 6 + ["R"],
        "A3": [OFF_CODE] * 6 + ["AL2"],
        "A4": [OFF_CODE] * 6 + ["DOLD"],
    }
    assert (
        ha.post(
            f"/wards/{wa}/periods/{p1['id']}/rosters", {"expected_version": 0, "cells": w1_cells}
        ).status_code
        == 201
    )
    assert (
        ha.post(f"/wards/{wa}/periods/{p1['id']}/publish", {"expected_version": 1}).status_code
        == 200
    )

    # Mutate live templates AFTER Week 1 is published:
    # (a) AL mutated leave -> work (15:00-23:00, 480m)
    # (b) R mutated rest -> work (08:00-16:00, 480m)
    # (c) AL2 archived
    # (d) DOLD archived
    owner.execute(
        "UPDATE shift_type SET state = 'work', counts_as_work_day = true, "
        "counts_as_rest_day = false, paid_minutes = 480, "
        "segments = %s, tags = ARRAY['day'], version = version + 1 "
        "WHERE ward_id = %s AND code = 'AL'",
        (Jsonb([{"start": "15:00", "end": "23:00", "day_offset": 0}]), wa),
    )
    owner.execute(
        "UPDATE shift_type SET state = 'work', counts_as_work_day = true, "
        "counts_as_rest_day = false, paid_minutes = 480, "
        "segments = %s, tags = ARRAY['day'], version = version + 1 "
        "WHERE ward_id = %s AND code = 'R'",
        (Jsonb([{"start": "08:00", "end": "16:00", "day_offset": 0}]), wa),
    )
    owner.execute(
        "UPDATE shift_type SET archived_at = now(), version = version + 1 "
        "WHERE ward_id = %s AND code IN ('AL2', 'DOLD')",
        (wa,),
    )
    owner.commit()

    p2 = _add_period(ha, wa, WEEK2_DATES[0], WEEK2_DATES[-1])
    # (1) A1, A2, A3 all work Mon A (08:00-16:00), A4 rests Mon:
    # MUST PASS with 0 violations (none of Sun AL, R, AL2 may become work!).
    w2_ok_cells = {
        "A1": ["A"] + [OFF_CODE] * 6,
        "A2": ["A"] + [OFF_CODE] * 6,
        "A3": ["A"] + [OFF_CODE] * 6,
        "A4": [OFF_CODE] * 7,
    }
    r_ok = ha.post(
        f"/wards/{wa}/periods/{p2['id']}/rosters/validate",
        {"base_version": 0, "cells": w2_ok_cells},
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["hard_violations"] == 0, (
        f"Historical AL/R/AL2 MUST stay rest/leave and allow Mon A: {r_ok.json()}"
    )

    # (2) A4 works Mon A (8h) after Sun archived DOLD (10h):
    # MUST FAIL BOTH r-rolling-2d-16h (18h > 16h) AND r-consec-work-max1!
    w2_bad_cells = {
        "A1": [OFF_CODE] * 7,
        "A2": [OFF_CODE] * 7,
        "A3": [OFF_CODE] * 7,
        "A4": ["A"] + [OFF_CODE] * 6,
    }
    r_bad = ha.post(
        f"/wards/{wa}/periods/{p2['id']}/rosters/validate",
        {"base_version": 0, "cells": w2_bad_cells},
    )
    assert r_bad.status_code == 200, r_bad.text
    bad_rids = {v["rule_id"] for v in r_bad.json()["violations"]}
    assert "r-rolling-2d-16h" in bad_rids, (
        f"Archived Sun DOLD (600m) + Mon A (480m) MUST violate 16h rolling cap: {r_bad.json()}"
    )
    assert "r-consec-work-max1" in bad_rids, r_bad.json()
    _ = (s_a1, s_a2, s_a3, s_a4)


def test_r8a_p1_1c_open_shift_claim_and_approve_blocked_on_cross_ward_float_out(
    owner: psycopg.Connection, client: Any
) -> None:
    """Auditor regression (P1-1 bypass via open_shifts / publish_roster_mutation):
    When nurse A1 is floated out from Home Ward A to Host Ward B on float_day:
    (1) Nurse A1 attempting to claim Ward A's open shift on float_day -> 409
        CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED.
    (2) Even if an open shift is already in 'claimed' state for A1 on float_day,
        Ward A head_nurse approving -> 403 FORBIDDEN_SERVICE_SCOPE, and
        dept_head_nurse approving while Ward B still holds matching external support -> 409
        CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED."""
    env = _setup_org(owner, client, "r8a-p11c-open-shift-guard")
    wa, wb, dept, tenant = env["wa"], env["wb"], env["dept"], env["tenant"]
    ha, hb, dh = env["ha"], env["hb"], env["dh"]

    for api, wid in ((ha, wa), (hb, wb)):
        for sh in (A, N, OFF):
            _add_shift(api, wid, sh)
    s_a1 = _add_staff(ha, wa, "A1", "EA01", "甲护士")
    s_b1 = _add_staff(hb, wb, "B1", "EB01", "乙护士")
    _grant_support(dh, dept, s_a1["id"], wa, wb)

    # Create nurse account bound to A1
    nurse_uid = admin.create_user(owner, tenant, "甲护士账号", "nurse", [wa])
    owner.execute(
        "UPDATE app_user SET staff_id = %s WHERE id = %s",
        (uuid.UUID(s_a1["id"]), nurse_uid),
    )
    owner.commit()
    na = Api(client, admin.issue_token(owner, nurse_uid))

    pa = _add_period(ha, wa, WEEK1_DATES[0], WEEK1_DATES[-1])
    pb = _add_period(hb, wb, WEEK1_DATES[0], WEEK1_DATES[-1])
    float_day = WEEK1_DATES[0]
    n_segs = [{"start": "22:00", "end": "06:00", "day_offset": 0}]

    # Seed & publish matching float-out in Ward A and incoming support in Ward B
    wa_cells = {"A1": ["N" if d == float_day else OFF_CODE for d in WEEK1_DATES]}
    wa_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "A1",
            "staff_id": s_a1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": "N" if d == float_day else OFF_CODE,
            "is_night": d == float_day,
            "segments": n_segs if d == float_day else [],
            "paid_minutes": 480 if d == float_day else 0,
            "service_scope": {"level": "ward", "id": str(wb if d == float_day else wa)},
            "source": "joint_solve",
        }
        for d in WEEK1_DATES
    ]
    assert (
        ha.post(
            f"/wards/{wa}/periods/{pa['id']}/rosters", {"expected_version": 0, "cells": wa_cells}
        ).status_code
        == 201
    )
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wa_assigns), uuid.UUID(pa["id"])),
    )
    owner.commit()
    assert (
        ha.post(f"/wards/{wa}/periods/{pa['id']}/publish", {"expected_version": 1}).status_code
        == 200
    )

    wb_cells = {"B1": [OFF_CODE] * 7}
    wb_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "B1",
            "staff_id": s_b1["id"],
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
            "staff": "A1",
            "staff_id": s_a1["id"],
            "home_ward_id": str(wa),
            "is_external_support": True,
            "date": float_day,
            "slot": "primary",
            "shift_code": "N",
            "is_night": True,
            "segments": n_segs,
            "paid_minutes": 480,
            "service_scope": {"level": "ward", "id": str(wb)},
            "source": "joint_solve",
        }
    ]
    assert (
        hb.post(
            f"/wards/{wb}/periods/{pb['id']}/rosters", {"expected_version": 0, "cells": wb_cells}
        ).status_code
        == 201
    )
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wb_assigns), uuid.UUID(pb["id"])),
    )
    owner.commit()
    assert (
        hb.post(f"/wards/{wb}/periods/{pb['id']}/publish", {"expected_version": 1}).status_code
        == 200
    )

    # Create open shift A on float_day in Ward A
    r_os = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/open-shifts",
        {"work_date": float_day, "shift_code": "A", "slot": "primary"},
    )
    assert r_os.status_code == 201, r_os.text
    os_row = r_os.json()

    # (1) Nurse A1 attempting to claim on float_day -> 409 CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED
    r_claim = na.post(
        f"/wards/{wa}/periods/{pa['id']}/open-shifts/{os_row['id']}/claim",
        {"expected_version": os_row["version"]},
    )
    assert_problem(r_claim, 409, "CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED")

    # (2) Force claimed state (simulating pre-existing claim prior to float-out) to test
    # transactional publish_roster_mutation guard directly:
    owner.execute(
        "UPDATE open_shift SET status = 'claimed', claimed_by_staff_id = %s, "
        "claimed_by_user_id = %s, claimed_at = now(), version = version + 1 WHERE id = %s",
        (uuid.UUID(s_a1["id"]), nurse_uid, uuid.UUID(os_row["id"])),
    )
    owner.commit()
    claimed_v = os_row["version"] + 1

    # Ward A head_nurse (no WB write) -> 403 FORBIDDEN_SERVICE_SCOPE
    r_app_ha = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/open-shifts/{os_row['id']}/approve",
        {"expected_version": claimed_v},
    )
    assert_problem(r_app_ha, 403, "FORBIDDEN_SERVICE_SCOPE")

    # dept_head_nurse (has WB write, but WB still holds matching incoming support) -> 409
    r_app_dh = dh.post(
        f"/wards/{wa}/periods/{pa['id']}/open-shifts/{os_row['id']}/approve",
        {"expected_version": claimed_v},
    )
    assert_problem(r_app_dh, 409, "CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED")
