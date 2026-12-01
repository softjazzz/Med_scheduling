"""Codex Round-7A Closure Tests (Items 1, 2, 3, 4).

Covers ALL backend requirements of Batch R7-A:
1. [Item 1 P0] Host Ward B incoming external support night exact deduplication:
   (a) Positive mirror dedup (A publishes Mon N at B -> B keeps exact Mon N -> counts ONCE)
   (b) Interval-only failure (cap=10, interval=48h; A publishes Mon N at B, B moves to Wed N)
   (c) Monthly-cap-only failure (interval=12h, cap=1; A publishes Mon N at B, B moves to Fri N)
   (d) Same person + date + code N, different segments OR missing segments -> NOT deduped -> REJECT
       (plus symmetric missing-segment fail-closed on Home Ward A float-out mirror dedup)
2. [Item 2 P0] Same-week unknown night counterfactual across ALL hard rules + cell_candidates:
   (a) Pregnant nurse with ONLY 1 shift in week (known night REJECT / unknown REJECT / day ALLOW)
   (b) Non-independent nurse with ONLY 1 shift in week (same triple)
   (c) User custom hard rule targeting night shifts via tags_any selector (same triple)
   (d) Negative control: editing another nurse while unaffected nurse has unknown shift ALLOWS
   (e) cell_candidates parity with /validate on HISTORICAL_NIGHT_STATUS_UNVERIFIED
3. [Item 3 P1] Single-ward float-out edit & revoke guard:
   - Ward A head_nurse editing or revoking float-out cell -> 403 FORBIDDEN_SERVICE_SCOPE
   - dept_head_nurse editing, switching-to-rest, or revoking/clearing float-out while Ward B holds
     matching external support record -> 409 CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED
   - Negative control: editing unrelated local nurse while float-out stays untouched -> 201 OK
4. [Item 4 P0] Historical frozen shift semantics across single-ward, joint 7-day, AND joint 14-day:
   (a) Sunday frozen night N -> N mutated to day -> T05 forbid (from N, to D) rejects Monday D,
       zero UNKNOWN_SHIFT, HN1.* never assigned on new days
   (b) Reverse control: Sunday frozen day D (is_night=False) -> D mutated to night (is_night=True)
       -> Monday night NOT falsely blocked by gov-night-interval / gov-consecutive-night-max,
       HD1.* never assigned on new days
   (c) Legacy user hard rule id="gov-restrict-legacy-1" preserved & enforced alongside real
       system pregnancy gov-restrict-* rules across single-ward, joint 7d, AND joint 14d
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
from nsched_api.domain.workbench import HISTORICAL_NIGHT_UNVERIFIED_RULE_ID

OFF_CODE = OFF["code"]
WEEK1_DATES = [f"2026-12-{d:02d}" for d in range(7, 14)]
WEEK2_DATES = [f"2026-12-{d:02d}" for d in range(14, 21)]
WEEK3_DATES = [f"2026-12-{d:02d}" for d in range(21, 28)]

SHIFT_D = {
    "code": "D",
    "display_name": "白班D",
    "state": "work",
    "segments": [{"start": "08:00", "end": "16:00"}],
    "paid_minutes": 480,
    "is_night": False,
    "tags": ["day"],
    "counts_as_work_day": True,
    "counts_as_rest_day": False,
    "color": "#4f86f7",
}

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
            "rules": [{"rule": rule, "meta": {"reason": "R7-A测试规则"}} for rule in rules],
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


def _seed_and_publish_home_ward_float_out(
    owner: psycopg.Connection,
    ha: Api,
    wa: uuid.UUID,
    wb: uuid.UUID,
    pa_id: str,
    staff_a1: dict[str, Any],
    *,
    float_date: str,
    segs: list[dict[str, Any]],
) -> None:
    """Seed & publish Home Ward A with staff_a1 floating out to Host Ward B on float_date."""
    wa_cells = {"A1": ["N" if d == float_date else OFF_CODE for d in WEEK1_DATES]}
    wa_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "A1",
            "staff_id": staff_a1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": "N" if d == float_date else OFF_CODE,
            "is_night": d == float_date,
            "segments": segs if d == float_date else [],
            "paid_minutes": 600 if d == float_date else 0,
            "service_scope": {"level": "ward", "id": str(wb if d == float_date else wa)},
            "source": "joint_solve",
        }
        for d in WEEK1_DATES
    ]
    r_seed = ha.post(
        f"/wards/{wa}/periods/{pa_id}/rosters",
        {"expected_version": 0, "cells": wa_cells},
    )
    assert r_seed.status_code == 201, r_seed.text
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wa_assigns), uuid.UUID(pa_id)),
    )
    owner.commit()
    r_pub = ha.post(f"/wards/{wa}/periods/{pa_id}/publish", {"expected_version": 1})
    assert r_pub.status_code == 200, r_pub.text


def _seed_host_ward_b_ext_night(
    owner: psycopg.Connection,
    hb: Api,
    wa: uuid.UUID,
    wb: uuid.UUID,
    pb_id: str,
    staff_a1: dict[str, Any],
    staff_b1: dict[str, Any],
    *,
    ext_date: str,
    segs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    wb_cells = {"B1": [OFF_CODE] * 7}
    wb_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "B1",
            "staff_id": staff_b1["id"],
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
            "staff_id": staff_a1["id"],
            "home_ward_id": str(wa),
            "is_external_support": True,
            "date": ext_date,
            "slot": "primary",
            "shift_code": "N",
            "is_night": True,
            "segments": segs,
            "paid_minutes": 600,
            "service_scope": {"level": "ward", "id": str(wb)},
            "source": "joint_solve",
        }
    ]
    r_seed = hb.post(
        f"/wards/{wb}/periods/{pb_id}/rosters",
        {"expected_version": 0, "cells": wb_cells},
    )
    assert r_seed.status_code == 201, r_seed.text
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wb_assigns), uuid.UUID(pb_id)),
    )
    owner.commit()
    return wb_assigns


# ---------------------------------------------------------------------------
# Item 1 [P0]: Host Ward B Incoming External Support Night Exact Deduplication
# ---------------------------------------------------------------------------


def test_r7a_item1_host_ward_b_mirror_dedup_positive(
    owner: psycopg.Connection, client: Any
) -> None:
    """Item 1(a): Home Ward A publishes Mon N at B -> Host Ward B keeps exact same Mon N
    (same segments) -> counts ONCE -> /validate 0 violations & /publish 200 (monthly cap=1, 48h)."""
    env = _setup_org(owner, client, "r7a-i1-pos")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]

    for w_api, wid in ((ha, wa), (hb, wb)):
        _add_shift(w_api, wid, A)
        _add_shift(w_api, wid, N)
        _add_shift(w_api, wid, OFF)

    _set_gov(nd, wa, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=2)
    _set_gov(nd, wb, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=2)

    a1 = _add_staff(ha, wa, "A1", "E-R7A-1A-A1", "A区支援护1")
    b1 = _add_staff(hb, wb, "B1", "E-R7A-1A-B1", "B区本区护1")
    _grant_support(dh, dept, a1["id"], wa, wb)

    pa = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    pb = _add_period(hb, wb, "2026-12-07", "2026-12-13")

    segs = [{"start": "22:00", "end": "08:00", "day_offset": 0}]
    _seed_and_publish_home_ward_float_out(
        owner, ha, wa, wb, pa["id"], a1, float_date="2026-12-07", segs=segs
    )
    wb_assigns = _seed_host_ward_b_ext_night(
        owner, hb, wa, wb, pb["id"], a1, b1, ext_date="2026-12-07", segs=segs
    )

    r_val = hb.post(
        f"/wards/{wb}/periods/{pb['id']}/rosters/validate",
        {"base_version": 1, "assignments": wb_assigns},
    )
    assert r_val.status_code == 200, r_val.text
    assert r_val.json()["hard_violations"] == 0, r_val.json()

    r_pub = hb.post(f"/wards/{wb}/periods/{pb['id']}/publish", {"expected_version": 1})
    assert r_pub.status_code == 200, r_pub.text


def test_r7a_item1_host_ward_b_moved_interval_only_failure(
    owner: psycopg.Connection, client: Any
) -> None:
    """Item 1(b): monthly cap=10, interval=48h. Home Ward A publishes Mon N at B; Host Ward B
    moves nurse to Wed N (38h < 48h) -> ONLY interval rule fails on B /validate & /publish."""
    env = _setup_org(owner, client, "r7a-i1-iv")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]

    for w_api, wid in ((ha, wa), (hb, wb)):
        _add_shift(w_api, wid, A)
        _add_shift(w_api, wid, N)
        _add_shift(w_api, wid, OFF)

    _set_gov(nd, wa, night_interval_hours=48, monthly_night_max=10, consecutive_night_max=3)
    _set_gov(nd, wb, night_interval_hours=48, monthly_night_max=10, consecutive_night_max=3)

    a1 = _add_staff(ha, wa, "A1", "E-R7A-1B-A1", "A区支援护1")
    b1 = _add_staff(hb, wb, "B1", "E-R7A-1B-B1", "B区本区护1")
    _grant_support(dh, dept, a1["id"], wa, wb)

    pa = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    pb = _add_period(hb, wb, "2026-12-07", "2026-12-13")

    segs = [{"start": "22:00", "end": "08:00", "day_offset": 0}]
    _seed_and_publish_home_ward_float_out(
        owner, ha, wa, wb, pa["id"], a1, float_date="2026-12-07", segs=segs
    )
    wb_assigns = _seed_host_ward_b_ext_night(
        owner, hb, wa, wb, pb["id"], a1, b1, ext_date="2026-12-09", segs=segs
    )

    r_val = hb.post(
        f"/wards/{wb}/periods/{pb['id']}/rosters/validate",
        {"base_version": 1, "assignments": wb_assigns},
    )
    assert r_val.status_code == 200, r_val.text
    val = r_val.json()
    val_rids = [v["rule_id"] for v in val["violations"]]
    assert val["hard_violations"] >= 1, val
    assert any(r.startswith("gov-night-interval") for r in val_rids), val_rids
    assert not any(r.startswith("gov-monthly-night-max") for r in val_rids), val_rids

    r_pub = hb.post(f"/wards/{wb}/periods/{pb['id']}/publish", {"expected_version": 1})
    assert_problem(r_pub, 422, "PUBLISH_BLOCKED")
    pub_rids = [e.get("rule_id", "") for e in r_pub.json().get("errors", [])]
    assert any(r.startswith("gov-night-interval") for r in pub_rids), pub_rids
    assert not any(r.startswith("gov-monthly-night-max") for r in pub_rids), pub_rids


def test_r7a_item1_host_ward_b_moved_monthly_cap_only_failure(
    owner: psycopg.Connection, client: Any
) -> None:
    """Item 1(c): interval=12h, monthly cap=1. Home Ward A publishes Mon N at B; Host Ward B
    moves nurse to Fri N (>=48h apart) -> ONLY monthly cap fails on B /validate & /publish."""
    env = _setup_org(owner, client, "r7a-i1-cap")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]

    for w_api, wid in ((ha, wa), (hb, wb)):
        _add_shift(w_api, wid, A)
        _add_shift(w_api, wid, N)
        _add_shift(w_api, wid, OFF)

    _set_gov(nd, wa, night_interval_hours=12, monthly_night_max=1, consecutive_night_max=3)
    _set_gov(nd, wb, night_interval_hours=12, monthly_night_max=1, consecutive_night_max=3)

    a1 = _add_staff(ha, wa, "A1", "E-R7A-1C-A1", "A区支援护1")
    b1 = _add_staff(hb, wb, "B1", "E-R7A-1C-B1", "B区本区护1")
    _grant_support(dh, dept, a1["id"], wa, wb)

    pa = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    pb = _add_period(hb, wb, "2026-12-07", "2026-12-13")

    segs = [{"start": "22:00", "end": "08:00", "day_offset": 0}]
    _seed_and_publish_home_ward_float_out(
        owner, ha, wa, wb, pa["id"], a1, float_date="2026-12-07", segs=segs
    )
    wb_assigns = _seed_host_ward_b_ext_night(
        owner, hb, wa, wb, pb["id"], a1, b1, ext_date="2026-12-11", segs=segs
    )

    r_val = hb.post(
        f"/wards/{wb}/periods/{pb['id']}/rosters/validate",
        {"base_version": 1, "assignments": wb_assigns},
    )
    assert r_val.status_code == 200, r_val.text
    val = r_val.json()
    val_rids = [v["rule_id"] for v in val["violations"]]
    assert val["hard_violations"] >= 1, val
    assert any(r.startswith("gov-monthly-night-max") for r in val_rids), val_rids
    assert not any(r.startswith("gov-night-interval") for r in val_rids), val_rids

    r_pub = hb.post(f"/wards/{wb}/periods/{pb['id']}/publish", {"expected_version": 1})
    assert_problem(r_pub, 422, "PUBLISH_BLOCKED")
    pub_rids = [e.get("rule_id", "") for e in r_pub.json().get("errors", [])]
    assert any(r.startswith("gov-monthly-night-max") for r in pub_rids), pub_rids
    assert not any(r.startswith("gov-night-interval") for r in pub_rids), pub_rids


def test_r7a_item1_host_ward_b_different_or_missing_segments_not_deduped(
    owner: psycopg.Connection, client: Any
) -> None:
    """Item 1(d): Same person + same date + same code N, DIFFERENT segments (22:00-08:00 vs
    20:00-06:00) OR missing/empty segments -> NOT deduplicated -> B /validate & /publish REJECT.
    Also verify symmetric fail-closed when Home Ward A float-out has missing segments."""
    env = _setup_org(owner, client, "r7a-i1-segs")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]

    for w_api, wid in ((ha, wa), (hb, wb)):
        _add_shift(w_api, wid, A)
        _add_shift(w_api, wid, N)
        _add_shift(w_api, wid, OFF)

    _set_gov(nd, wa, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=2)
    _set_gov(nd, wb, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=2)

    a1 = _add_staff(ha, wa, "A1", "E-R7A-1D-A1", "A区支援护1")
    b1 = _add_staff(hb, wb, "B1", "E-R7A-1D-B1", "B区本区护1")
    _grant_support(dh, dept, a1["id"], wa, wb)

    pa = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    pb = _add_period(hb, wb, "2026-12-07", "2026-12-13")

    # Home Ward A publishes Mon N (22:00-08:00)
    _seed_and_publish_home_ward_float_out(
        owner,
        ha,
        wa,
        wb,
        pa["id"],
        a1,
        float_date="2026-12-07",
        segs=[{"start": "22:00", "end": "08:00", "day_offset": 0}],
    )

    # Case 1: Host Ward B has Mon N with DIFFERENT segments (20:00-06:00) -> NOT deduped -> REJECT
    wb_diff = _seed_host_ward_b_ext_night(
        owner,
        hb,
        wa,
        wb,
        pb["id"],
        a1,
        b1,
        ext_date="2026-12-07",
        segs=[{"start": "20:00", "end": "06:00", "day_offset": 0}],
    )
    r_val_diff = hb.post(
        f"/wards/{wb}/periods/{pb['id']}/rosters/validate",
        {"base_version": 1, "assignments": wb_diff},
    )
    assert r_val_diff.status_code == 200, r_val_diff.text
    assert r_val_diff.json()["hard_violations"] >= 1, r_val_diff.json()
    r_pub_diff = hb.post(f"/wards/{wb}/periods/{pb['id']}/publish", {"expected_version": 1})
    assert_problem(r_pub_diff, 422, "PUBLISH_BLOCKED")

    # Case 2: Host Ward B has Mon N with MISSING/EMPTY segments ([]) -> fail closed -> NOT deduped
    wb_empty = [dict(x, segments=[]) if x.get("is_external_support") else x for x in wb_diff]
    owner.execute(
        "UPDATE roster_version SET assignments = %s WHERE period_id = %s AND version = 1",
        (Jsonb(wb_empty), uuid.UUID(pb["id"])),
    )
    owner.commit()
    r_val_empty = hb.post(
        f"/wards/{wb}/periods/{pb['id']}/rosters/validate",
        {"base_version": 1, "assignments": wb_empty},
    )
    assert r_val_empty.status_code == 200, r_val_empty.text
    assert r_val_empty.json()["hard_violations"] >= 1, r_val_empty.json()
    r_pub_empty = hb.post(f"/wards/{wb}/periods/{pb['id']}/publish", {"expected_version": 1})
    assert_problem(r_pub_empty, 422, "PUBLISH_BLOCKED")

    # Case 3 (Symmetric check on _is_float_out_published_mirror):
    # Host Ward B publishes Mon N with segments, Home Ward A validates Mon float-out with EMPTY
    # segments -> must NOT deduplicate!
    pb2 = _add_period(hb, wb, "2026-12-14", "2026-12-20")
    pa2 = _add_period(ha, wa, "2026-12-14", "2026-12-20")
    segs_w2 = [{"start": "22:00", "end": "08:00", "day_offset": 0}]
    wb2_assigns = [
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
        for d in WEEK2_DATES
    ] + [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "A1",
            "staff_id": a1["id"],
            "home_ward_id": str(wa),
            "is_external_support": True,
            "date": "2026-12-14",
            "slot": "primary",
            "shift_code": "N",
            "is_night": True,
            "segments": segs_w2,
            "paid_minutes": 600,
            "service_scope": {"level": "ward", "id": str(wb)},
            "source": "joint_solve",
        }
    ]
    r_b2 = hb.post(
        f"/wards/{wb}/periods/{pb2['id']}/rosters",
        {"expected_version": 0, "cells": {"B1": [OFF_CODE] * 7}},
    )
    assert r_b2.status_code == 201, r_b2.text
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wb2_assigns), uuid.UUID(pb2["id"])),
    )
    owner.commit()
    # Relax monthly_night_max to 2 on wa/wb so pb2 (Dec 14, same month as Dec 7!) publishes cleanly,
    # while Dec 14 vs Dec 14 still triggers 48h interval if NOT deduplicated!
    _set_gov(
        nd,
        wa,
        expected_version=1,
        night_interval_hours=48,
        monthly_night_max=2,
        consecutive_night_max=2,
    )
    _set_gov(
        nd,
        wb,
        expected_version=1,
        night_interval_hours=48,
        monthly_night_max=2,
        consecutive_night_max=2,
    )
    r_b2_pub = hb.post(f"/wards/{wb}/periods/{pb2['id']}/publish", {"expected_version": 1})
    assert r_b2_pub.status_code == 200, r_b2_pub.text

    wa2_empty_fo = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "A1",
            "staff_id": a1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": "N" if d == "2026-12-14" else OFF_CODE,
            "is_night": d == "2026-12-14",
            "segments": [],  # Missing segments on float-out side!
            "paid_minutes": 600 if d == "2026-12-14" else 0,
            "service_scope": {"level": "ward", "id": str(wb if d == "2026-12-14" else wa)},
            "source": "joint_solve",
        }
        for d in WEEK2_DATES
    ]
    r_a2 = ha.post(
        f"/wards/{wa}/periods/{pa2['id']}/rosters",
        {"expected_version": 0, "cells": {"A1": ["N"] + [OFF_CODE] * 6}},
    )
    assert r_a2.status_code == 201, r_a2.text
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wa2_empty_fo), uuid.UUID(pa2["id"])),
    )
    owner.commit()
    r_a2_val = ha.post(
        f"/wards/{wa}/periods/{pa2['id']}/rosters/validate",
        {"base_version": 1, "assignments": wa2_empty_fo},
    )
    assert r_a2_val.status_code == 200, r_a2_val.text
    assert r_a2_val.json()["hard_violations"] >= 1, (
        f"Float-out with empty segments MUST fail closed and NOT deduplicate: {r_a2_val.json()}"
    )


# ---------------------------------------------------------------------------
# Item 2 [P0]: Same-Week Unknown Night Counterfactual (T03 + User Rules + cell_candidates)
# ---------------------------------------------------------------------------


def _run_single_shift_unknown_triple(
    owner: psycopg.Connection,
    ha: Api,
    wa: uuid.UUID,
    period_id: str,
    staff: dict[str, Any],
    *,
    expected_known_night_rule_prefix: str,
) -> None:
    """Verify triple on a nurse with ONLY 1 work shift in the week (Mon EV):
    1. known night -> REJECT (expected_known_night_rule_prefix)
    2. night_status='unknown' -> REJECT (HISTORICAL_NIGHT_STATUS_UNVERIFIED)
    3. known day -> ALLOW (0 violations, /publish 200)
    """
    scode = staff["code"]
    cells = {scode: ["EV"] + [OFF_CODE] * 6}
    r_seed = ha.post(
        f"/wards/{wa}/periods/{period_id}/rosters",
        {"expected_version": 0, "cells": cells},
    )
    assert r_seed.status_code == 201, r_seed.text

    def _make_assigns(mode: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for i, d in enumerate(WEEK1_DATES):
            if i == 0:
                entry: dict[str, Any] = {
                    "assignment_id": f"single-{scode}-{d}",
                    "staff": scode,
                    "staff_id": staff["id"],
                    "date": d,
                    "slot": "primary",
                    "shift_code": "EV",
                    "segments": [{"start": "16:00", "end": "23:00", "day_offset": 0}],
                    "paid_minutes": 420,
                    "service_scope": {"level": "ward", "id": str(wa)},
                    "source": "manual",
                }
                if mode == "night":
                    entry["is_night"] = True
                elif mode == "unknown":
                    entry["night_status"] = "unknown"
                else:
                    entry["is_night"] = False
                out.append(entry)
            else:
                out.append(
                    {
                        "assignment_id": f"single-{scode}-{d}",
                        "staff": scode,
                        "staff_id": staff["id"],
                        "date": d,
                        "slot": "primary",
                        "shift_code": OFF_CODE,
                        "is_night": False,
                        "segments": [],
                        "paid_minutes": 0,
                        "service_scope": {"level": "ward", "id": str(wa)},
                        "source": "manual",
                    }
                )
        return out

    # 1. Known night -> REJECT
    a_night = _make_assigns("night")
    owner.execute(
        "UPDATE roster_version SET assignments = %s, hard_violations = 0, publishable = true "
        "WHERE period_id = %s AND version = 1",
        (Jsonb(a_night), uuid.UUID(period_id)),
    )
    owner.commit()
    r_vn = ha.post(
        f"/wards/{wa}/periods/{period_id}/rosters/validate",
        {"base_version": 1, "assignments": a_night},
    )
    assert r_vn.status_code == 200, r_vn.text
    rids_n = [v["rule_id"] for v in r_vn.json()["violations"]]
    assert r_vn.json()["hard_violations"] >= 1, r_vn.json()
    assert any(r.startswith(expected_known_night_rule_prefix) for r in rids_n), rids_n
    r_pn = ha.post(f"/wards/{wa}/periods/{period_id}/publish", {"expected_version": 1})
    assert_problem(r_pn, 422, "PUBLISH_BLOCKED")

    # 2. Unknown -> REJECT (HISTORICAL_NIGHT_STATUS_UNVERIFIED)
    a_unk = _make_assigns("unknown")
    owner.execute(
        "UPDATE roster_version SET assignments = %s, hard_violations = 0, publishable = true "
        "WHERE period_id = %s AND version = 1",
        (Jsonb(a_unk), uuid.UUID(period_id)),
    )
    owner.commit()
    r_vu = ha.post(
        f"/wards/{wa}/periods/{period_id}/rosters/validate",
        {"base_version": 1, "assignments": a_unk},
    )
    assert r_vu.status_code == 200, r_vu.text
    rids_u = [v["rule_id"] for v in r_vu.json()["violations"]]
    assert r_vu.json()["hard_violations"] >= 1, (
        f"Expected HISTORICAL_NIGHT_STATUS_UNVERIFIED for unknown single shift, got {r_vu.json()}"
    )
    assert HISTORICAL_NIGHT_UNVERIFIED_RULE_ID in rids_u, rids_u
    r_pu = ha.post(f"/wards/{wa}/periods/{period_id}/publish", {"expected_version": 1})
    assert_problem(r_pu, 422, "PUBLISH_BLOCKED")
    assert any(
        e.get("rule_id") == HISTORICAL_NIGHT_UNVERIFIED_RULE_ID
        for e in r_pu.json().get("errors", [])
    ), r_pu.json()

    # 3. Known day -> ALLOW (0 violations, /publish 200)
    a_day = _make_assigns("day")
    owner.execute(
        "UPDATE roster_version SET assignments = %s, hard_violations = 0, publishable = true "
        "WHERE period_id = %s AND version = 1",
        (Jsonb(a_day), uuid.UUID(period_id)),
    )
    owner.commit()
    r_vd = ha.post(
        f"/wards/{wa}/periods/{period_id}/rosters/validate",
        {"base_version": 1, "assignments": a_day},
    )
    assert r_vd.status_code == 200, r_vd.text
    assert r_vd.json()["hard_violations"] == 0, r_vd.json()
    r_pd = ha.post(f"/wards/{wa}/periods/{period_id}/publish", {"expected_version": 1})
    assert r_pd.status_code == 200, r_pd.text


def test_r7a_item2_pregnant_nurse_single_shift_unknown_counterfactual(
    owner: psycopg.Connection, client: Any
) -> None:
    """Item 2(a): Pregnant nurse with ONLY 1 shift in the week."""
    env = _setup_org(owner, client, "r7a-i2-preg")
    wa, ha, nd = env["wa"], env["ha"], env["nd"]
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, SHIFT_EV)
    _add_shift(ha, wa, N)
    _add_shift(ha, wa, OFF)
    _set_gov(nd, wa, pregnancy_prohibition_enabled=True, night_interval_hours=48)
    s1 = _add_staff(ha, wa, "P1", "E-R7A-2A-1", "孕期护1")
    r_preg = ha.post(
        f"/wards/{wa}/staff/{s1['id']}/pregnancy-lactation",
        {"status_type": "pregnancy", "start_date": "2026-12-01", "end_date": "2026-12-31"},
    )
    assert r_preg.status_code == 201, r_preg.text
    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    _run_single_shift_unknown_triple(
        owner, ha, wa, p1["id"], s1, expected_known_night_rule_prefix="gov-restrict-"
    )


def test_r7a_item2_non_independent_nurse_single_shift_unknown_counterfactual(
    owner: psycopg.Connection, client: Any
) -> None:
    """Item 2(b): Non-independent trainee nurse with ONLY 1 shift in the week."""
    env = _setup_org(owner, client, "r7a-i2-indep")
    wa, ha, nd = env["wa"], env["ha"], env["nd"]
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, SHIFT_EV)
    _add_shift(ha, wa, N)
    _add_shift(ha, wa, OFF)
    _set_gov(nd, wa, independent_duty_check_enabled=True, night_interval_hours=48)
    s1 = _add_staff(ha, wa, "T1", "E-R7A-2B-1", "见习护1", labels=["no_night"])
    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    _run_single_shift_unknown_triple(
        owner, ha, wa, p1["id"], s1, expected_known_night_rule_prefix="gov-independent-duty"
    )


def test_r7a_item2_user_custom_night_selector_rule_unknown_counterfactual(
    owner: psycopg.Connection, client: Any
) -> None:
    """Item 2(c): User custom hard rule targeting night shifts via tags selector."""
    env = _setup_org(owner, client, "r7a-i2-custom")
    wa, ha = env["wa"], env["ha"]
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, SHIFT_EV)
    _add_shift(ha, wa, N)
    _add_shift(ha, wa, OFF)
    s1 = _add_staff(ha, wa, "U1", "E-R7A-2C-1", "自定义禁夜护1")
    _set_rules(
        ha,
        wa,
        [
            {
                "id": "custom-no-night-u1",
                "template": "T03",
                "priority": "hard",
                "business_label": "自定义禁排夜班",
                "params": {
                    "staff": {"ids": ["U1"]},
                    "shifts": {"tags_any": ["night"]},
                    "mode": "deny",
                },
            }
        ],
    )
    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    _run_single_shift_unknown_triple(
        owner, ha, wa, p1["id"], s1, expected_known_night_rule_prefix="custom-no-night-u1"
    )


def test_r7a_item2_negative_control_unaffected_unknown_allows_other_nurse_edit(
    owner: psycopg.Connection, client: Any
) -> None:
    """Item 2(d): Editing another nurse while an unaffected nurse has an unknown shift
    (that flips no hard rule) STILL succeeds on /publish."""
    env = _setup_org(owner, client, "r7a-i2-neg")
    wa, ha, nd = env["wa"], env["ha"], env["nd"]
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, SHIFT_EV)
    _add_shift(ha, wa, N)
    _add_shift(ha, wa, OFF)
    _set_gov(nd, wa, night_interval_hours=48, monthly_night_max=4, consecutive_night_max=2)

    s1 = _add_staff(ha, wa, "S1", "E-R7A-2D-1", "护1")
    s2 = _add_staff(ha, wa, "S2", "E-R7A-2D-2", "护2")
    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")

    cells = {
        "S1": ["EV"] + [OFF_CODE] * 6,
        "S2": ["A"] + [OFF_CODE] * 6,
    }
    r_seed = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters",
        {"expected_version": 0, "cells": cells},
    )
    assert r_seed.status_code == 201, r_seed.text

    assigns: list[dict[str, Any]] = []
    for i, d in enumerate(WEEK1_DATES):
        # S1 has Mon EV with night_status='unknown' (no other nights, no T03 ban -> flips nothing!)
        if i == 0:
            assigns.append(
                {
                    "assignment_id": f"neg-s1-{d}",
                    "staff": "S1",
                    "staff_id": s1["id"],
                    "date": d,
                    "slot": "primary",
                    "shift_code": "EV",
                    "night_status": "unknown",
                    "segments": [{"start": "16:00", "end": "23:00", "day_offset": 0}],
                    "paid_minutes": 420,
                    "service_scope": {"level": "ward", "id": str(wa)},
                    "source": "manual",
                }
            )
        else:
            assigns.append(
                {
                    "assignment_id": f"neg-s1-{d}",
                    "staff": "S1",
                    "staff_id": s1["id"],
                    "date": d,
                    "slot": "primary",
                    "shift_code": OFF_CODE,
                    "is_night": False,
                    "segments": [],
                    "paid_minutes": 0,
                    "service_scope": {"level": "ward", "id": str(wa)},
                    "source": "manual",
                }
            )
        assigns.append(
            {
                "assignment_id": f"neg-s2-{d}",
                "staff": "S2",
                "staff_id": s2["id"],
                "date": d,
                "slot": "primary",
                "shift_code": "A" if i == 0 else OFF_CODE,
                "is_night": False,
                "segments": (
                    [{"start": "08:00", "end": "16:00", "day_offset": 0}] if i == 0 else []
                ),
                "paid_minutes": 480 if i == 0 else 0,
                "service_scope": {"level": "ward", "id": str(wa)},
                "source": "manual",
            }
        )
    owner.execute(
        "UPDATE roster_version SET assignments = %s WHERE period_id = %s AND version = 1",
        (Jsonb(assigns), uuid.UUID(p1["id"])),
    )
    owner.commit()

    # Edit S2 on Tue -> A, leaving S1's Mon unknown untouched
    edited_assigns = [
        (
            {
                "assignment_id": "neg-s2-2026-12-08",
                "staff": "S2",
                "staff_id": s2["id"],
                "date": "2026-12-08",
                "slot": "primary",
                "shift_code": "A",
                "service_scope": {"level": "ward", "id": str(wa)},
            }
            if x["staff"] == "S2" and x["date"] == "2026-12-08"
            else x
        )
        for x in assigns
    ]
    r_save = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters",
        {"expected_version": 1, "assignments": edited_assigns},
    )
    assert r_save.status_code == 201, r_save.text
    assert r_save.json()["hard_violations"] == 0, r_save.json()

    r_pub = ha.post(f"/wards/{wa}/periods/{p1['id']}/publish", {"expected_version": 2})
    assert r_pub.status_code == 200, r_pub.text


def test_r7a_item2_cell_candidates_parity_with_validate(
    owner: psycopg.Connection, client: Any
) -> None:
    """Item 2(e): When placing N on Wed triggers HISTORICAL_NIGHT_STATUS_UNVERIFIED in /validate
    (due to Mon night_status='unknown' + 48h interval), /rosters/cell-candidates MUST also mark N
    compliant=False while marking compliant day shift A compliant=True."""
    env = _setup_org(owner, client, "r7a-i2-cand")
    wa, ha, nd = env["wa"], env["ha"], env["nd"]
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, SHIFT_EV)
    _add_shift(ha, wa, N)
    _add_shift(ha, wa, OFF)
    _set_gov(nd, wa, night_interval_hours=48, monthly_night_max=8, consecutive_night_max=3)

    s1 = _add_staff(ha, wa, "S1", "E-R7A-2E-1", "护1")
    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")

    cells = {"S1": ["EV"] + [OFF_CODE] * 6}
    r_seed = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters",
        {"expected_version": 0, "cells": cells},
    )
    assert r_seed.status_code == 201, r_seed.text

    assigns = [
        {
            "assignment_id": f"cand-s1-{d}",
            "staff": "S1",
            "staff_id": s1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": "EV" if i == 0 else OFF_CODE,
            **(
                {
                    "night_status": "unknown",
                    "segments": [{"start": "16:00", "end": "23:00", "day_offset": 0}],
                    "paid_minutes": 420,
                }
                if i == 0
                else {
                    "is_night": False,
                    "segments": [],
                    "paid_minutes": 0,
                }
            ),
            "service_scope": {"level": "ward", "id": str(wa)},
            "source": "manual",
        }
        for i, d in enumerate(WEEK1_DATES)
    ]
    owner.execute(
        "UPDATE roster_version SET assignments = %s WHERE period_id = %s AND version = 1",
        (Jsonb(assigns), uuid.UUID(p1["id"])),
    )
    owner.commit()

    # Verify /validate rejects placing N on Tue 2026-12-08 with HISTORICAL_NIGHT_STATUS_UNVERIFIED
    cand_n_assigns = [
        (
            {
                "assignment_id": "cand-s1-2026-12-08",
                "staff": "S1",
                "staff_id": s1["id"],
                "date": "2026-12-08",
                "slot": "primary",
                "shift_code": "N",
                "service_scope": {"level": "ward", "id": str(wa)},
            }
            if x["date"] == "2026-12-08"
            else x
        )
        for x in assigns
    ]
    r_val_n = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/validate",
        {"base_version": 1, "assignments": cand_n_assigns},
    )
    assert r_val_n.status_code == 200, r_val_n.text
    assert any(
        v["rule_id"] == HISTORICAL_NIGHT_UNVERIFIED_RULE_ID for v in r_val_n.json()["violations"]
    ), r_val_n.json()

    # /rosters/cell-candidates for (S1, 2026-12-08) MUST match: N compliant=False, A compliant=True!
    r_cc = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/cell-candidates",
        {
            "base_version": 1,
            "staff": "S1",
            "date": "2026-12-08",
            "assignments": assigns,
        },
    )
    assert r_cc.status_code == 200, r_cc.text
    opts = {o["shift_code"]: o for o in r_cc.json()["options"] if o["slot"] == "primary"}
    assert opts["N"]["compliant"] is False, f"Expected N non-compliant in cell-candidates: {opts}"
    assert opts["N"]["hard_violations"] >= 1, opts["N"]
    assert opts["A"]["compliant"] is True, f"Expected A compliant in cell-candidates: {opts}"


# ---------------------------------------------------------------------------
# Item 3 [P1]: Single-Ward Float-Out Edit & Revoke Guard (403 & 409)
# ---------------------------------------------------------------------------


def test_r7a_item3_float_out_single_ward_edit_and_revoke_blocked(
    owner: psycopg.Connection, client: Any
) -> None:
    """Item 3: Single-ward save_manual_version rejects unauthorized or inconsistent edits/revokes
    of existing float-out cells while allowing unrelated local nurse edits."""
    env = _setup_org(owner, client, "r7a-i3-float")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh = env["ha"], env["hb"], env["dh"]

    for w_api, wid in ((ha, wa), (hb, wb)):
        _add_shift(w_api, wid, A)
        _add_shift(w_api, wid, N)
        _add_shift(w_api, wid, OFF)

    a1 = _add_staff(ha, wa, "A1", "E-R7A-3-A1", "外派护1")
    a2 = _add_staff(ha, wa, "A2", "E-R7A-3-A2", "本区护2")
    b1 = _add_staff(hb, wb, "B1", "E-R7A-3-B1", "B区护1")
    _grant_support(dh, dept, a1["id"], wa, wb)

    pa = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    pb = _add_period(hb, wb, "2026-12-07", "2026-12-13")

    segs_a = [{"start": "08:00", "end": "16:00", "day_offset": 0}]

    # Seed Ward A v1 with A1 floating out to Ward B on Mon (A) and A2 local OFF
    wa_assigns: list[dict[str, Any]] = []
    for d in WEEK1_DATES:
        is_fo = d == "2026-12-07"
        wa_assigns.append(
            {
                "assignment_id": str(uuid.uuid4()),
                "staff": "A1",
                "staff_id": a1["id"],
                "date": d,
                "slot": "primary",
                "shift_code": "A" if is_fo else OFF_CODE,
                "is_night": False,
                "segments": segs_a if is_fo else [],
                "paid_minutes": 480 if is_fo else 0,
                "service_scope": {"level": "ward", "id": str(wb if is_fo else wa)},
                "source": "joint_solve",
            }
        )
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
    r_sa = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/rosters",
        {"expected_version": 0, "cells": {"A1": ["A"] + [OFF_CODE] * 6, "A2": [OFF_CODE] * 7}},
    )
    assert r_sa.status_code == 201, r_sa.text
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wa_assigns), uuid.UUID(pa["id"])),
    )

    # Seed Ward B v1 with matching incoming external support A1 on Mon (A)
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
            "staff": "A1",
            "staff_id": a1["id"],
            "home_ward_id": str(wa),
            "is_external_support": True,
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "A",
            "is_night": False,
            "segments": segs_a,
            "paid_minutes": 480,
            "service_scope": {"level": "ward", "id": str(wb)},
            "source": "joint_solve",
        }
    ]
    r_sb = hb.post(
        f"/wards/{wb}/periods/{pb['id']}/rosters",
        {"expected_version": 0, "cells": {"B1": [OFF_CODE] * 7}},
    )
    assert r_sb.status_code == 201, r_sb.text
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wb_assigns), uuid.UUID(pb["id"])),
    )
    owner.commit()

    def _mut(new_code: str | None, new_scope_id: str | None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for x in wa_assigns:
            if x["staff"] == "A1" and x["date"] == "2026-12-07":
                if new_code is None:
                    continue  # cell cleared
                out.append(
                    {
                        "assignment_id": x["assignment_id"],
                        "staff": "A1",
                        "staff_id": a1["id"],
                        "date": "2026-12-07",
                        "slot": "primary",
                        "shift_code": new_code,
                        "service_scope": {"level": "ward", "id": new_scope_id or str(wb)},
                    }
                )
            else:
                out.append(x)
        return out

    # 1. Ward A head_nurse modifies float-out shift_code (preserving scope=wb) -> 403
    r_ha_mod = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/rosters",
        {"expected_version": 1, "assignments": _mut("N", str(wb))},
    )
    assert_problem(r_ha_mod, 403, "FORBIDDEN_SERVICE_SCOPE")

    # 2. Ward A head_nurse pulls back float-out (scope changed back to wa) -> 403
    r_ha_pull = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/rosters",
        {"expected_version": 1, "assignments": _mut(OFF_CODE, str(wa))},
    )
    assert_problem(r_ha_pull, 403, "FORBIDDEN_SERVICE_SCOPE")

    # 3. Ward A head_nurse clears float-out cell -> 403
    r_ha_clr = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/rosters",
        {"expected_version": 1, "assignments": _mut(None, None)},
    )
    assert_problem(r_ha_clr, 403, "FORBIDDEN_SERVICE_SCOPE")

    # 4. dept_head_nurse (HAS write permission on wb) modifies float-out shift_code -> 409
    r_dh_mod = dh.post(
        f"/wards/{wa}/periods/{pa['id']}/rosters",
        {"expected_version": 1, "assignments": _mut("N", str(wb))},
    )
    assert_problem(r_dh_mod, 409, "CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED")

    # 5. dept_head_nurse switches float-out cell to rest/off -> 409
    r_dh_rest = dh.post(
        f"/wards/{wa}/periods/{pa['id']}/rosters",
        {"expected_version": 1, "assignments": _mut(OFF_CODE, str(wb))},
    )
    assert_problem(r_dh_rest, 409, "CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED")

    # 6. dept_head_nurse pulls back scope to wa OR clears cell -> 409
    r_dh_pull = dh.post(
        f"/wards/{wa}/periods/{pa['id']}/rosters",
        {"expected_version": 1, "assignments": _mut(OFF_CODE, str(wa))},
    )
    assert_problem(r_dh_pull, 409, "CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED")
    r_dh_clr = dh.post(
        f"/wards/{wa}/periods/{pa['id']}/rosters",
        {"expected_version": 1, "assignments": _mut(None, None)},
    )
    assert_problem(r_dh_clr, 409, "CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED")

    # 7. Negative control: editing unrelated local nurse A2 while A1's float-out is untouched -> 201
    ok_assigns = [
        (
            {
                "assignment_id": x["assignment_id"],
                "staff": "A2",
                "staff_id": a2["id"],
                "date": "2026-12-07",
                "slot": "primary",
                "shift_code": "A",
                "service_scope": {"level": "ward", "id": str(wa)},
            }
            if x["staff"] == "A2" and x["date"] == "2026-12-07"
            else x
        )
        for x in wa_assigns
    ]
    r_ok = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/rosters",
        {"expected_version": 1, "assignments": ok_assigns},
    )
    assert r_ok.status_code == 201, r_ok.text


# ---------------------------------------------------------------------------
# Item 4 [P0!]: Historical Frozen Shift Semantics in Single-Ward, Joint 7d, Joint 14d
# ---------------------------------------------------------------------------


def _build_all_three_snapshots(
    app_dsn: str,
    tenant_id: uuid.UUID,
    dept_id: uuid.UUID,
    wa: uuid.UUID,
    wb: uuid.UUID,
    pa_w2: dict[str, Any],
    pa_w3: dict[str, Any],
    pb_w2: dict[str, Any],
    pb_w3: dict[str, Any],
) -> tuple[Any, Any, Any]:
    """Build single-ward (W2), joint 7-day (W2), and joint 14-day (W2+W3) snapshots."""
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx(
            tenant_id,
            read_ward_ids=[wa, wb],
            write_ward_ids=[wa, wb],
            read_department_ids=[dept_id],
            write_department_ids=[dept_id],
            actor_role="dept_head_nurse",
        ) as conn:
            p_w2_row = conn.execute(
                "SELECT id, ward_id, start_date, end_date, origin, holidays, "
                "roster_version, published_version, requests_version "
                "FROM schedule_period WHERE id = %s",
                (uuid.UUID(pa_w2["id"]),),
            ).fetchone()
            assert p_w2_row is not None
            snap_single = build_snapshot(conn, wa, p_w2_row)
            snap_j7 = build_joint_snapshot(
                conn,
                tenant_id=tenant_id,
                department_id=dept_id,
                ward_period_pairs=[(wa, uuid.UUID(pa_w2["id"])), (wb, uuid.UUID(pb_w2["id"]))],
            )
            snap_j14 = build_fortnight_joint_snapshot(
                conn,
                tenant_id=tenant_id,
                department_id=dept_id,
                fortnight_wards=[
                    (wa, uuid.UUID(pa_w2["id"]), uuid.UUID(pa_w3["id"])),
                    (wb, uuid.UUID(pb_w2["id"]), uuid.UUID(pb_w3["id"])),
                ],
            )
            return snap_single, snap_j7, snap_j14
    finally:
        db.close()


def test_r7a_item4_historical_frozen_night_mutated_to_day_t05_forbid_all_modes(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """Item 4(a) P0 counterexample: Sunday frozen night N, later N mutated to day; hard rule
    T05 forbid (from_shifts=['N'], to_shifts=['D']). Verify Monday D is REJECTED across
    single-ward, joint 7-day, AND joint 14-day, with zero UNKNOWN_SHIFT, and HN1.* is NEVER
    assigned on any new day."""
    env = _setup_org(owner, client, "r7a-i4-hist-n2d")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, nd = env["ha"], env["hb"], env["nd"]

    shift_m = {
        "code": "M",
        "display_name": "夜班M",
        "state": "work",
        "segments": [{"start": "22:00", "end": "08:00"}],
        "paid_minutes": 600,
        "is_night": True,
        "tags": ["night"],
        "counts_as_work_day": True,
        "counts_as_rest_day": False,
        "color": "#6366f1",
    }
    sh_n_a = _add_shift(ha, wa, N)
    _add_shift(ha, wa, shift_m)
    _add_shift(ha, wa, SHIFT_D)
    _add_shift(ha, wa, OFF)
    _add_shift(hb, wb, N)
    _add_shift(hb, wb, shift_m)
    _add_shift(hb, wb, SHIFT_D)
    _add_shift(hb, wb, OFF)

    _set_gov(nd, wa, night_interval_hours=48, monthly_night_max=8, consecutive_night_max=2)
    _set_gov(nd, wb, night_interval_hours=48, monthly_night_max=8, consecutive_night_max=2)

    _add_staff(ha, wa, "A1", "E-R7A-4A-A1", "A区护1")
    _add_staff(hb, wb, "B1", "E-R7A-4A-B1", "B区护1")

    # Hard rule T05 forbid: from_shifts=['N'], to_shifts=['D']
    _set_rules(
        ha,
        wa,
        [
            {
                "id": "forbid-n-to-d",
                "template": "T05",
                "priority": "hard",
                "business_label": "夜班后禁止接白班D",
                "params": {
                    "kind": "forbid",
                    "from_shifts": {"codes": ["N"]},
                    "to_shifts": {"codes": ["D"]},
                },
            }
        ],
    )

    # Week 1: publish A1 working N on Sunday 2026-12-13 (frozen is_night=True!)
    pa_w1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    r_w1 = ha.post(
        f"/wards/{wa}/periods/{pa_w1['id']}/rosters",
        {"expected_version": 0, "cells": {"A1": [OFF_CODE] * 6 + ["N"]}},
    )
    assert r_w1.status_code == 201, r_w1.text
    r_pub1 = ha.post(f"/wards/{wa}/periods/{pa_w1['id']}/publish", {"expected_version": 1})
    assert r_pub1.status_code == 200, r_pub1.text

    # Mutate live shift N on Ward A to DAY (is_night=False, tags=['day'])!
    r_patch = ha.patch(
        f"/wards/{wa}/shift-types/{sh_n_a['id']}",
        {
            "expected_version": sh_n_a["version"],
            "is_night": False,
            "tags": ["day"],
            "segments": [{"start": "08:00", "end": "16:00"}],
        },
    )
    assert r_patch.status_code == 200, r_patch.text

    # Create Week 2 and Week 3 periods on both wards
    pa_w2 = _add_period(ha, wa, "2026-12-14", "2026-12-20")
    pa_w3 = _add_period(ha, wa, "2026-12-21", "2026-12-27")
    pb_w2 = _add_period(hb, wb, "2026-12-14", "2026-12-20")
    pb_w3 = _add_period(hb, wb, "2026-12-21", "2026-12-27")

    snap_single, snap_j7, snap_j14 = _build_all_three_snapshots(
        app_dsn, env["tenant"], dept, wa, wb, pa_w2, pa_w3, pb_w2, pb_w3
    )

    for mode, snap in (("single", snap_single), ("joint-7d", snap_j7), ("joint-14d", snap_j14)):
        parsed = parse_problem(snap.problem)
        assert parsed.problem is not None, f"[{mode}] parse_problem failed: {parsed.issues}"
        assert not any(i.code == "UNKNOWN_SHIFT" for i in parsed.issues), parsed.issues

        # 1. Attempting Monday D on A1 MUST be REJECTED by T05 forbid!
        prob = parsed.problem
        # Determine mapped D shift code for WA in this problem
        d_code = next(
            s.code
            for s in prob.shift_types
            if s.code == "D" or (s.code.startswith("D.") and s.ward_id == "WA")
        )
        off_code = next(s.code for s in prob.shift_types if s.state == "rest")
        test_roster: dict[tuple[str, date], str] = {}
        days = (
            [date.fromisoformat(x) for x in WEEK2_DATES]
            if mode != "joint-14d"
            else [date.fromisoformat(x) for x in WEEK2_DATES + WEEK3_DATES]
        )
        for st in prob.staff:
            for d in days:
                test_roster[(st.id, d)] = (
                    d_code if (st.id == "A1" and d == date(2026, 12, 14)) else off_code
                )
        ev = evaluate(prob, test_roster)
        assert any("forbid-n-to-d" in v.rule_id for v in ev.violations), (
            f"[{mode}] Monday D after Sunday frozen night N MUST fail forbid-n-to-d! "
            f"violations={ev.violations}, tail={snap.problem.get('history', {}).get('tail')}"
        )

        # 2. Solving MUST succeed AND NEVER assign any HN* alias on any horizon day!
        res = solve(prob, SolveOptions(time_limit_s=5.0))
        assert res.status in ("optimal", "feasible"), f"[{mode}] solve failed: {res.status}"
        assert res.roster is not None
        assert not any(code.startswith("HN") for code in res.roster.values()), (
            f"[{mode}] HN* historical alias MUST NEVER be assigned on horizon days: {res.roster}"
        )


def test_r7a_item4_historical_frozen_day_mutated_to_night_no_false_block_all_modes(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """Item 4(b) Reverse control: Sunday explicitly frozen DAY D (is_night=False), later D
    mutated to NIGHT (is_night=True). Verify Monday night is NOT falsely blocked by
    gov-night-interval / gov-consecutive-night-max across single-ward, joint 7d, and joint 14d."""
    env = _setup_org(owner, client, "r7a-i4-hist-d2n")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, nd = env["ha"], env["hb"], env["nd"]

    sh_d_a = _add_shift(ha, wa, SHIFT_D)
    _add_shift(ha, wa, N)
    _add_shift(ha, wa, OFF)
    _add_shift(hb, wb, SHIFT_D)
    _add_shift(hb, wb, N)
    _add_shift(hb, wb, OFF)

    # Strict night governance: 48h interval AND consecutive_night_max = 1
    _set_gov(nd, wa, night_interval_hours=48, monthly_night_max=8, consecutive_night_max=1)
    _set_gov(nd, wb, night_interval_hours=48, monthly_night_max=8, consecutive_night_max=1)

    _add_staff(ha, wa, "A1", "E-R7A-4B-A1", "A区护1")
    _add_staff(hb, wb, "B1", "E-R7A-4B-B1", "B区护1")

    # Week 1: publish A1 working DAY D (is_night=False!) on Sunday 2026-12-13
    pa_w1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    r_w1 = ha.post(
        f"/wards/{wa}/periods/{pa_w1['id']}/rosters",
        {"expected_version": 0, "cells": {"A1": [OFF_CODE] * 6 + ["D"]}},
    )
    assert r_w1.status_code == 201, r_w1.text
    r_pub1 = ha.post(f"/wards/{wa}/periods/{pa_w1['id']}/publish", {"expected_version": 1})
    assert r_pub1.status_code == 200, r_pub1.text

    # Mutate live shift D on Ward A to NIGHT (is_night=True, tags=['night'])!
    r_patch = ha.patch(
        f"/wards/{wa}/shift-types/{sh_d_a['id']}",
        {
            "expected_version": sh_d_a["version"],
            "is_night": True,
            "tags": ["night"],
            "segments": [{"start": "22:00", "end": "08:00"}],
        },
    )
    assert r_patch.status_code == 200, r_patch.text

    pa_w2 = _add_period(ha, wa, "2026-12-14", "2026-12-20")
    pa_w3 = _add_period(ha, wa, "2026-12-21", "2026-12-27")
    pb_w2 = _add_period(hb, wb, "2026-12-14", "2026-12-20")
    pb_w3 = _add_period(hb, wb, "2026-12-21", "2026-12-27")

    snap_single, snap_j7, snap_j14 = _build_all_three_snapshots(
        app_dsn, env["tenant"], dept, wa, wb, pa_w2, pa_w3, pb_w2, pb_w3
    )

    for mode, snap in (("single", snap_single), ("joint-7d", snap_j7), ("joint-14d", snap_j14)):
        parsed = parse_problem(snap.problem)
        assert parsed.problem is not None, f"[{mode}] parse_problem failed: {parsed.issues}"
        assert not any(i.code == "UNKNOWN_SHIFT" for i in parsed.issues), parsed.issues

        prob = parsed.problem
        n_code = next(
            s.code
            for s in prob.shift_types
            if s.code == "N" or (s.code.startswith("N.") and s.ward_id == "WA")
        )
        off_code = next(s.code for s in prob.shift_types if s.state == "rest")
        days = (
            [date.fromisoformat(x) for x in WEEK2_DATES]
            if mode != "joint-14d"
            else [date.fromisoformat(x) for x in WEEK2_DATES + WEEK3_DATES]
        )
        test_roster: dict[tuple[str, date], str] = {}
        for st in prob.staff:
            for d in days:
                test_roster[(st.id, d)] = (
                    n_code if (st.id == "A1" and d == date(2026, 12, 14)) else off_code
                )
        ev = (
            evaluate_schedule(
                prob,
                test_roster,
                ward_assignments={("A1", date(2026, 12, 14)): "WA"},
            )
            if mode != "single"
            else evaluate(prob, test_roster)
        )
        assert ev.violations == (), (
            f"[{mode}] Monday night N after Sunday frozen DAY D MUST NOT be falsely blocked! "
            f"violations={ev.violations}, tail={snap.problem.get('history', {}).get('tail')}"
        )

        # Also verify solving never assigns any HD* historical alias on horizon days
        res = solve(prob, SolveOptions(time_limit_s=5.0))
        assert res.status in ("optimal", "feasible"), f"[{mode}] solve failed: {res.status}"
        assert res.roster is not None
        assert not any(code.startswith("HD") for code in res.roster.values()), (
            f"[{mode}] HD* historical alias MUST NEVER be assigned on horizon days: {res.roster}"
        )


def test_r7a_item4_legacy_user_rule_gov_restrict_prefix_preserved_all_modes(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """Item 4(c): Legacy user hard rule saved with id='gov-restrict-legacy-1' (T03 deny on shift A)
    is PRESERVED and ENFORCED in single-ward, joint 7-day, AND joint 14-day even alongside real
    system pregnancy gov-restrict-* rules."""
    env = _setup_org(owner, client, "r7a-i4-legacy-gov")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, nd = env["ha"], env["hb"], env["nd"]

    for w_api, wid in ((ha, wa), (hb, wb)):
        _add_shift(w_api, wid, A)
        _add_shift(w_api, wid, N)
        _add_shift(w_api, wid, OFF)

    _set_gov(nd, wa, pregnancy_prohibition_enabled=True, night_interval_hours=48)
    _set_gov(nd, wb, pregnancy_prohibition_enabled=True, night_interval_hours=48)

    a1 = _add_staff(ha, wa, "A1", "E-R7A-4C-A1", "A区护1")
    _add_staff(hb, wb, "B1", "E-R7A-4C-B1", "B区护1")

    # Add real system pregnancy restriction on A1 (emits system gov-restrict-A1-1 banning N)
    r_preg = ha.post(
        f"/wards/{wa}/staff/{a1['id']}/pregnancy-lactation",
        {"status_type": "pregnancy", "start_date": "2026-12-01", "end_date": "2026-12-31"},
    )
    assert r_preg.status_code == 201, r_preg.text

    # Inject legacy user rule with id='gov-restrict-legacy-1' (T03 deny on shift A for A1)
    # directly into rule_set_version (simulating pre-reservation legacy DB data)
    legacy_entries = [
        {
            "rule": {
                "id": "gov-restrict-legacy-1",
                "template": "T03",
                "priority": "hard",
                "business_label": "历史遗留用户禁白班规则",
                "params": {
                    "staff": {"ids": ["A1"]},
                    "shifts": {"codes": ["A"]},
                    "mode": "deny",
                },
            },
            "meta": {
                "source_level": "ward",
                "reason": "历史遗留自定义规则",
            },
        }
    ]
    owner.execute(
        "INSERT INTO rule_set_version "
        "(tenant_id, ward_id, version, rules, note, created_by, public_note) "
        "VALUES (%s, %s, 1, %s, %s, %s, true)",
        (env["tenant"], wa, Jsonb(legacy_entries), "legacy gov-restrict rule", env["ha_id"]),
    )
    owner.execute("UPDATE ward SET rule_set_version = 1 WHERE id = %s", (wa,))
    owner.commit()

    pa_w2 = _add_period(ha, wa, "2026-12-14", "2026-12-20")
    pa_w3 = _add_period(ha, wa, "2026-12-21", "2026-12-27")
    pb_w2 = _add_period(hb, wb, "2026-12-14", "2026-12-20")
    pb_w3 = _add_period(hb, wb, "2026-12-21", "2026-12-27")

    snap_single, snap_j7, snap_j14 = _build_all_three_snapshots(
        app_dsn, env["tenant"], dept, wa, wb, pa_w2, pa_w3, pb_w2, pb_w3
    )

    for mode, snap in (("single", snap_single), ("joint-7d", snap_j7), ("joint-14d", snap_j14)):
        parsed = parse_problem(snap.problem)
        assert parsed.problem is not None, f"[{mode}] parse_problem failed: {parsed.issues}"
        prob = parsed.problem
        rule_ids = [r.id for r in prob.rules]
        assert any("gov-restrict-legacy-1" in rid for rid in rule_ids), (
            f"[{mode}] Legacy user rule gov-restrict-legacy-1 was DROPPED! rule_ids={rule_ids}"
        )
        # Also confirm real system pregnancy restriction is still active (A1 cannot work N)
        assert any("gov-restrict-A1" in rid for rid in rule_ids), (
            f"[{mode}] Real system pregnancy rule missing! rule_ids={rule_ids}"
        )

        # Evaluate roster assigning A1 -> A on Mon: MUST fail gov-restrict-legacy-1!
        off_code = next(s.code for s in prob.shift_types if s.state == "rest")
        days = (
            [date.fromisoformat(x) for x in WEEK2_DATES]
            if mode != "joint-14d"
            else [date.fromisoformat(x) for x in WEEK2_DATES + WEEK3_DATES]
        )
        roster_a = {
            (st.id, d): ("A" if (st.id == "A1" and d == date(2026, 12, 14)) else off_code)
            for st in prob.staff
            for d in days
        }
        ev_a = evaluate(prob, roster_a)
        assert any("gov-restrict-legacy-1" in v.rule_id for v in ev_a.violations), (
            f"[{mode}] Legacy rule gov-restrict-legacy-1 did not block A1->A! {ev_a.violations}"
        )
        # Evaluate roster assigning A1 -> N on Mon: MUST still fail system pregnancy rule!
        roster_n = {
            (st.id, d): ("N" if (st.id == "A1" and d == date(2026, 12, 14)) else off_code)
            for st in prob.staff
            for d in days
        }
        ev_n = evaluate(prob, roster_n)
        assert any("gov-restrict-A1" in v.rule_id for v in ev_n.violations), (
            f"[{mode}] System pregnancy rule did not block A1->N! {ev_n.violations}"
        )


def test_r7a_item4d_legacy_gov_restrict_rule_does_not_suppress_db_pregnancy_window(
    owner: psycopg.Connection, client: Any
) -> None:
    """Auditor P1 guard: a legacy user T03 rule named `gov-restrict-legacy-1` (with ranges denying
    day shift A) MUST NOT suppress synthesizing pregnant nurse A1's real DB pregnancy restriction
    window when the last live night template is turned off and a frozen night is validated."""
    env = _setup_org(owner, client, "r7a-item4d-legacy-restrict-no-bypass")
    wa, ha, nd = env["wa"], env["ha"], env["nd"]

    _add_shift(ha, wa, A)
    n_row = _add_shift(ha, wa, N)
    _add_shift(ha, wa, OFF)
    _set_gov(nd, wa, pregnancy_prohibition_enabled=True)

    a1 = _add_staff(ha, wa, "A1", "E-R7A-4D-1", "孕期护A1")
    r_preg = ha.post(
        f"/wards/{wa}/staff/{a1['id']}/pregnancy-lactation",
        {
            "status_type": "pregnancy",
            "start_date": "2026-12-14",
            "end_date": "2026-12-20",
        },
    )
    assert r_preg.status_code == 201, r_preg.text

    # Save v1 while N is still a night shift (freezing is_night=True on v1)
    pa = _add_period(ha, wa, "2026-12-14", "2026-12-20")
    r_v1 = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/rosters",
        {"expected_version": 0, "cells": {"A1": ["N"] + [OFF_CODE] * 6}},
    )
    assert r_v1.status_code == 201, r_v1.text
    v1_assigns = ha.get(f"/wards/{wa}/periods/{pa['id']}/rosters/1").json()["assignments"]

    # Turn off the last live night template so snapshot.build() has night_codes == []
    r_off = ha.patch(
        f"/wards/{wa}/shift-types/{n_row['id']}",
        {"expected_version": n_row["version"], "is_night": False, "tags": ["day"]},
    )
    assert r_off.status_code == 200, r_off.text

    legacy_entries = [
        {
            "rule": {
                "id": "gov-restrict-legacy-1",
                "template": "T03",
                "priority": "hard",
                "business_label": "遗留自定义白班禁排",
                "params": {
                    "staff": {"ids": ["A1"]},
                    "shifts": {"codes": ["A"]},
                    "mode": "deny",
                    "ranges": [{"start": "2026-12-14", "end": "2026-12-20"}],
                },
            },
            "meta": {"source_level": "ward", "reason": "历史自定义"},
        }
    ]
    owner.execute(
        "INSERT INTO rule_set_version "
        "(tenant_id, ward_id, version, rules, note, created_by, public_note) "
        "VALUES (%s, %s, 1, %s, %s, %s, true)",
        (env["tenant"], wa, Jsonb(legacy_entries), "legacy gov-restrict with ranges", env["ha_id"]),
    )
    owner.execute("UPDATE ward SET rule_set_version = 1 WHERE id = %s", (wa,))
    owner.commit()

    r_val = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/rosters/validate",
        {"base_version": 1, "assignments": v1_assigns},
    )
    assert r_val.status_code == 200, r_val.text
    val = r_val.json()
    assert val["hard_violations"] >= 1, f"Pregnancy restriction bypassed by legacy rule! {val}"
    assert any(v["rule_id"].startswith("gov-restrict-A1") for v in val["violations"]), val
