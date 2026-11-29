"""Codex independent audit Batch 2 regression & golden conservation suite (P1-10 .. P1-18).

Covers:
- P1-10: Unified publish path for change requests & open shifts (frozen attrs, approval cleanup,
  transactional plan work-hours sync).
- P1-11: Server real-time timestamps for nurse mobile/PC on-call arrive & handover (exact 3-min
  ledger), ignoring client spoofed +15/+45min timestamps, manager PC backfill audit flag.
- P1-12: Night allowance claim deduplication across plan/adjusted/actual calibers (single item).
- P1-13: Settled-month on-call resync idempotency (strictly no_op, 0 new hours/deltas).
- P1-14: Unified ward+month advisory lock (dual-connection concurrency) & stale-claim refusal
  (409 CLAIM_STALE_NEEDS_REGENERATE) when unattached deltas or new night entries exist.
- P1-15: Settled-month correction original_record authenticity (422 INVALID_ORIGINAL_RECORD)
  & per-batch FIFO remaining_minutes comp-leave expiry (never negative).
- P1-16: Concurrent incremental performance push serialization & atomic claiming (single-count
  JSON payload sum across parallel threads).
- P1-17: Lost-lease worker cannot delete new worker's solve_period_lock (single & joint).
- P1-18: Monthly JSON (`display_cells` + `assignments`) and Excel export include on-call shifts
  (both primary+standby and on-call-only days).
- Golden financial conservation end-to-end test: single nurse, single night shift through
  plan -> gate punch -> claim -> freeze -> on-call/month resync -> concurrent performance push.
"""

from __future__ import annotations

import io
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

import openpyxl
import psycopg
import pytest
from conftest import DBNAME, Api, assert_problem, privacy_settings
from fastapi.testclient import TestClient

from nsched_api import admin
from nsched_api.db import Database
from nsched_api.domain import oncall as oncall_domain
from nsched_api.pgcluster import OWNER_ROLE, LocalCluster
from nsched_api.worker import Worker

API = "/api/v1"


def _hdr(token: str, *, idem: bool = False, channel: str | None = None) -> dict[str, str]:
    h = {"Authorization": f"Bearer {token}"}
    if idem:
        h["Idempotency-Key"] = str(uuid.uuid4())
    if channel:
        h["X-Client-Channel"] = channel
    return h


def _seed_ward_env(owner: psycopg.Connection, *, approval_required: bool = False) -> dict[str, Any]:
    t = admin.create_tenant(owner, "Batch2财务守恒医院")
    campus = admin.create_site(owner, t, "C1", "中心院区")
    dept = admin.create_department(owner, t, "D1", "内科大科", campus)
    w1 = admin.create_ward(owner, t, "W1", "心内一区", [campus], department_id=dept)

    nd_id = admin.create_user(owner, t, "护理部管理员", "nursing_dept")
    admin.grant_org_scope(owner, t, nd_id, "tenant", t, "write")
    dh_id = admin.create_user(owner, t, "大科护士长", "dept_head_nurse")
    admin.grant_org_scope(owner, t, dh_id, "department", dept, "write")
    hn_id = admin.create_user(owner, t, "心内护士长", "head_nurse", [w1])

    s1 = uuid.uuid4()
    s2 = uuid.uuid4()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels, pools) "
        "VALUES (%s, %s, %s, 'S01', 'EMP001', '张甲', ARRAY['N2'], ARRAY['rotating']), "
        "       (%s, %s, %s, 'S02', 'EMP002', '李乙', ARRAY['N1'], ARRAY['rotating'])",
        (s1, t, w1, s2, t, w1),
    )
    n1_id = admin.create_user(owner, t, "张甲", "nurse", [w1], staff_id=s1)
    n2_id = admin.create_user(owner, t, "李乙", "nurse", [w1], staff_id=s2)

    nd_tok = admin.issue_token(owner, nd_id)
    dh_tok = admin.issue_token(owner, dh_id)
    hn_tok = admin.issue_token(owner, hn_id)
    n1_tok = admin.issue_token(owner, n1_id)
    n2_tok = admin.issue_token(owner, n2_id)

    # Seed standard shift types: A (day 480m), N (night 480m), 休 (rest), 备班, 二值
    owner.execute(
        """
        INSERT INTO shift_type (
            id, tenant_id, ward_id, code, display_name, color, state, segments,
            paid_minutes, tags, counts_as_work_day, counts_as_rest_day,
            is_night, night_allowance_eligible, overtime_eligible, perf_eligible, sort_order
        ) VALUES
        (%s, %s, %s, 'A', '白班', '#1677ff', 'work',
         '[{"start":"08:00","end":"16:00","day_offset":0}]'::jsonb,
         480, ARRAY['day'], true, false, false, false, false, true, 1),
        (%s, %s, %s, 'N', '夜班', '#722ed1', 'work',
         '[{"start":"22:00","end":"06:00","day_offset":0}]'::jsonb,
         480, ARRAY['night'], true, false, true, true, false, true, 2),
        (%s, %s, %s, '休', '休息', '#52c41a', 'rest', '[]'::jsonb,
         0, ARRAY['rest'], false, true, false, false, false, false, 3),
        (%s, %s, %s, '备班', '病区备班', '#13c2c2', 'work',
         '[{"start":"18:00","end":"22:00","day_offset":0}]'::jsonb,
         0, ARRAY['standby'], false, false, false, false, false, false, 4),
        (%s, %s, %s, '二值', '大科二值', '#fa8c16', 'work',
         '[{"start":"22:00","end":"08:00","day_offset":0}]'::jsonb,
         0, ARRAY['oncall_tier2'], false, false, false, false, false, false, 5)
        """,
        (
            uuid.uuid4(),
            t,
            w1,
            uuid.uuid4(),
            t,
            w1,
            uuid.uuid4(),
            t,
            w1,
            uuid.uuid4(),
            t,
            w1,
            uuid.uuid4(),
            t,
            w1,
        ),
    )

    # Seed tenant night allowance standard: N -> 12000 cents (¥120.00)
    std_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO night_allowance_standard "
        "(id, tenant_id, scope_level, scope_id, shift_code, staff_level, unit_amount_cents, "
        "effective_from, created_by, updated_by) "
        "VALUES (%s, %s, 'tenant', %s, 'N', '*', 12000, '2026-01-01', %s, %s)",
        (std_id, t, t, nd_id, nd_id),
    )

    return {
        "tenant": t,
        "campus": campus,
        "dept": dept,
        "ward": w1,
        "s1": s1,
        "s2": s2,
        "nd_id": nd_id,
        "dh_id": dh_id,
        "hn_id": hn_id,
        "n1_id": n1_id,
        "nd_tok": nd_tok,
        "dh_tok": dh_tok,
        "hn_tok": hn_tok,
        "n1_tok": n1_tok,
        "n2_tok": n2_tok,
        "std_id": std_id,
        "approval_required": approval_required,
    }


def test_p1_10_unified_publish_preserves_frozen_attrs_clears_approvals_syncs_hours(
    client: TestClient, owner: psycopg.Connection
) -> None:
    """P1-10: Both change_request and open_shift publish mutations preserve frozen attributes on
    unchanged assignments, invalidate stale approvals, and sync plan work_hour_entry atomically."""
    env = _seed_ward_env(owner, approval_required=True)
    w = str(env["ward"])
    hn = Api(client, env["hn_tok"])
    dh = Api(client, env["dh_tok"])
    n1 = Api(client, env["n1_tok"])
    n2 = Api(client, env["n2_tok"])

    # Create approval_required period 2026-11-09..2026-11-15
    p = hn.post(
        f"/wards/{w}/periods",
        {"start_date": "2026-11-09", "end_date": "2026-11-15", "approval_required": True},
    ).json()
    pid = p["id"]

    # Save v1: S01 works N on Nov 9 (paid_minutes=480, segments 22:00-06:00), S02 works A on Nov 9
    r_v1 = hn.post(
        f"/wards/{w}/periods/{pid}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "S01": ["N", "休", "休", "休", "休", "休", "休"],
                "S02": ["A", "休", "休", "休", "休", "休", "休"],
            },
        },
    )
    assert r_v1.status_code == 201, r_v1.text
    v1_detail = hn.get(f"/wards/{w}/periods/{pid}/rosters/1").json()
    s01_nov9_v1 = next(
        a for a in v1_detail["assignments"] if a["staff"] == "S01" and a["date"] == "2026-11-09"
    )
    assert s01_nov9_v1["paid_minutes"] == 480
    assert s01_nov9_v1["is_night"] is True
    assert s01_nov9_v1["segments"] == [{"start": "22:00", "end": "06:00", "day_offset": 0}]
    orig_aid = s01_nov9_v1["assignment_id"]
    orig_sv = s01_nov9_v1["shift_version"]

    # Submit -> Approve -> Publish v1
    sub = hn.post(f"/wards/{w}/periods/{pid}/approvals/submit", {"expected_version": 1}).json()
    assert (
        dh.post(
            f"/wards/{w}/periods/{pid}/approvals/{sub['id']}/approve", {"expected_version": 1}
        ).status_code
        == 200
    )
    pub = hn.post(f"/wards/{w}/periods/{pid}/publish", {"expected_version": 1, "version": 1})
    assert pub.status_code == 200, pub.text

    # Mutate shift N template AFTER publish (480->600m, 21:00-07:00, version++)
    owner.execute(
        "UPDATE shift_type "
        "SET paid_minutes = 600, "
        '    segments = \'[{"start":"21:00","end":"07:00","day_offset":0}]\'::jsonb, '
        "    version = version + 1 "
        "WHERE tenant_id = %s AND ward_id = %s AND code = 'N'",
        (env["tenant"], env["ward"]),
    )

    # 1) Change request on S02 Nov 10 (休 -> A), leaving S01 Nov 9 UNCHANGED
    cr = n2.post(
        f"/wards/{w}/periods/{pid}/change-requests",
        {
            "request_type": "roster_change",
            "target_date": "2026-11-10",
            "payload": {"shift_code": "A", "slot": "primary"},
            "note": "补白班",
        },
    )
    assert cr.status_code == 201, cr.text
    cr_app = hn.post(
        f"/wards/{w}/periods/{pid}/change-requests/{cr.json()['id']}/approve",
        {"expected_version": cr.json()["version"], "note": "同意补班"},
    )
    assert cr_app.status_code == 200, cr_app.text
    assert cr_app.json()["applied_roster_version"] == 2

    # Read back v2: unchanged S01 Nov 9 MUST preserve frozen attrs (NOT 600 / 21:00-07:00!)
    v2_detail = hn.get(f"/wards/{w}/periods/{pid}/rosters/2").json()
    s01_nov9_v2 = next(
        a for a in v2_detail["assignments"] if a["staff"] == "S01" and a["date"] == "2026-11-09"
    )
    assert s01_nov9_v2["assignment_id"] == orig_aid
    assert s01_nov9_v2["shift_version"] == orig_sv
    assert s01_nov9_v2["paid_minutes"] == 480
    assert s01_nov9_v2["is_night"] is True
    assert s01_nov9_v2["segments"] == [{"start": "22:00", "end": "06:00", "day_offset": 0}]

    # Old approval on v1 MUST be invalidated (0 active pending/approved records left!)
    active_approvals = owner.execute(
        "SELECT count(*) FROM roster_approval "
        "WHERE period_id = %s AND status IN ('pending_approval', 'approved')",
        (pid,),
    ).fetchone()
    assert active_approvals is not None and active_approvals[0] == 0

    # Work-hour plan ledger MUST be synced to v2 in the same transaction!
    plan_v2 = owner.execute(
        "SELECT staff_id, work_date, shift_code, source_version, workload_minutes "
        "FROM work_hour_entry "
        "WHERE tenant_id = %s AND ward_id = %s AND caliber = 'plan' AND NOT is_superseded "
        "ORDER BY work_date, staff_id",
        (env["tenant"], env["ward"]),
    ).fetchall()
    assert any(
        r[0] == env["s2"] and r[1].isoformat() == "2026-11-10" and r[2] == "A" and r[3] == 2
        for r in plan_v2
    ), f"Expected S02 Nov 10 plan entry synced at v2, got {plan_v2}"

    # 2) Open shift publish mutation on Nov 11 (S01 claims A) also preserves S01 Nov 9 frozen attrs
    #    and syncs plan hours to v3!
    os_create = hn.post(
        f"/wards/{w}/periods/{pid}/open-shifts",
        {"work_date": "2026-11-11", "shift_code": "A", "slot": "primary", "note": "增援白班"},
    )
    assert os_create.status_code == 201, os_create.text
    os_id = os_create.json()["id"]
    os_claim = n1.post(
        f"/wards/{w}/periods/{pid}/open-shifts/{os_id}/claim",
        {"expected_version": os_create.json()["version"]},
    )
    assert os_claim.status_code == 200, os_claim.text
    os_app = hn.post(
        f"/wards/{w}/periods/{pid}/open-shifts/{os_id}/approve",
        {"expected_version": os_claim.json()["version"], "note": "同意认领"},
    )
    assert os_app.status_code == 200, os_app.text
    assert os_app.json()["applied_roster_version"] == 3

    v3_detail = hn.get(f"/wards/{w}/periods/{pid}/rosters/3").json()
    s01_nov9_v3 = next(
        a for a in v3_detail["assignments"] if a["staff"] == "S01" and a["date"] == "2026-11-09"
    )
    assert s01_nov9_v3["assignment_id"] == orig_aid
    assert s01_nov9_v3["paid_minutes"] == 480
    assert s01_nov9_v3["segments"] == [{"start": "22:00", "end": "06:00", "day_offset": 0}]

    plan_v3 = owner.execute(
        "SELECT staff_id, work_date, shift_code, source_version "
        "FROM work_hour_entry "
        "WHERE tenant_id = %s AND ward_id = %s AND caliber = 'plan' AND NOT is_superseded",
        (env["tenant"], env["ward"]),
    ).fetchall()
    assert any(
        r[0] == env["s1"] and r[1].isoformat() == "2026-11-11" and r[2] == "A" and r[3] == 3
        for r in plan_v3
    )


def test_p1_11_oncall_real_server_timestamp_and_exact_3min_ledger(
    client: TestClient, owner: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-11: Nurse real-time arrive/handover ignores fabricated +15/+45min client timestamps,
    records exact 3 minutes in work_hour_entry, and manager PC backfill sets backfilled=true."""
    env = _seed_ward_env(owner)
    dh = Api(client, env["dh_tok"])

    # Create & publish Tier-2 schedule for S01 on 2026-11-10
    d_res = dh.post(
        "/oncall/definitions",
        {
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": str(env["dept"]),
            "name": "内科二值",
            "shift_code": "二值",
            "default_segments": [{"start": "18:00", "end": "08:00", "day_offset": 0}],
        },
    ).json()
    assert (
        dh.put(
            f"/oncall/definitions/{d_res['id']}/rotation",
            {
                "expected_version": d_res["version"],
                "members": [{"staff_id": str(env["s1"]), "sort_order": 0}],
            },
        ).status_code
        == 200
    )
    s_res = dh.post(
        "/oncall/schedules",
        {"definition_id": d_res["id"], "duty_date": "2026-11-10", "staff_id": str(env["s1"])},
    ).json()
    assert (
        dh.post(
            "/oncall/schedules/publish",
            {
                "tier": "oncall_tier2",
                "scope_level": "department",
                "scope_id": str(env["dept"]),
                "date_from": "2026-11-10",
                "date_to": "2026-11-10",
            },
        ).status_code
        == 200
    )

    ev = dh.post(
        "/oncall/events",
        {
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": s_res["id"],
            "called_at": "2026-11-10T20:00:00+08:00",
            "call_reason": "急诊增援",
        },
    ).json()
    ev_id = ev["id"]

    # Nurse arrives at server clock 20:01 while attempting to spoof arrived_at = 20:15 (+15m)
    monkeypatch.setattr(
        oncall_domain, "_now_shanghai", lambda: datetime.fromisoformat("2026-11-10T20:01:00+08:00")
    )
    r_arr = client.post(
        f"{API}/oncall/events/{ev_id}/arrive",
        json={
            "arrived_at": "2026-11-10T20:15:00+08:00",
            "arrival_note": "移动端签到",
            "expected_version": 1,
        },
        headers=_hdr(env["n1_tok"], idem=True, channel="h5"),
    )
    assert r_arr.status_code == 200, r_arr.text
    assert r_arr.json()["arrived_at"].startswith("2026-11-10T20:01:00")

    # Nurse hands over 3 min later at 20:04 while trying to spoof +45m even without h5 header
    monkeypatch.setattr(
        oncall_domain, "_now_shanghai", lambda: datetime.fromisoformat("2026-11-10T20:04:00+08:00")
    )
    r_ho = client.post(
        f"{API}/oncall/events/{ev_id}/handover",
        json={
            "handed_over_at": "2026-11-10T20:46:00+08:00",
            "handover_note": "移动端交接",
            "expected_version": 2,
        },
        headers=_hdr(env["n1_tok"], idem=True),
    )
    assert r_ho.status_code == 200, r_ho.text
    assert r_ho.json()["actual_on_duty_minutes"] == 3

    # Work-hour ledger MUST record strictly 3 minutes!
    whe = owner.execute(
        "SELECT workload_minutes, performance_minutes FROM work_hour_entry "
        "WHERE tenant_id = %s AND source_kind = 'oncall_actual' AND source_entity_id = %s",
        (env["tenant"], ev_id),
    ).fetchone()
    assert whe == (3, 3)

    # Audit event for nurse self-handover marks backfilled=false
    aud_nurse = owner.execute(
        "SELECT detail FROM audit_event "
        "WHERE action = 'oncall.event.handover' AND target_id = %s ORDER BY id DESC LIMIT 1",
        (ev_id,),
    ).fetchone()
    assert aud_nurse is not None and aud_nurse[0]["backfilled"] is False

    # Manager explicit PC backfill records custom timestamp and marks backfilled=true
    ev2 = dh.post(
        "/oncall/events",
        {
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": s_res["id"],
            "called_at": "2026-11-10T21:00:00+08:00",
            "call_reason": "补录测试",
        },
    ).json()
    r_bf_arr = dh.post(
        f"/oncall/events/{ev2['id']}/arrive",
        {"arrived_at": "2026-11-10T21:05:00+08:00", "expected_version": 1},
    )
    assert r_bf_arr.status_code == 200, r_bf_arr.text
    r_bf_ho = dh.post(
        f"/oncall/events/{ev2['id']}/handover",
        {"handed_over_at": "2026-11-10T21:25:00+08:00", "expected_version": 2},
    )
    assert r_bf_ho.status_code == 200 and r_bf_ho.json()["actual_on_duty_minutes"] == 20
    aud_mgr = owner.execute(
        "SELECT detail FROM audit_event "
        "WHERE action = 'oncall.event.handover' AND target_id = %s ORDER BY id DESC LIMIT 1",
        (ev2["id"],),
    ).fetchone()
    assert aud_mgr is not None and aud_mgr[0]["backfilled"] is True


def test_p1_12_night_allowance_deduplicates_plan_and_actual_punch(
    client: TestClient, owner: psycopg.Connection
) -> None:
    """P1-12: One published night plan + one gate punch for same staff/date -> 1 claim item."""
    env = _seed_ward_env(owner)
    w = str(env["ward"])
    hn = Api(client, env["hn_tok"])
    nd = Api(client, env["nd_tok"])

    # Publish 1 night shift for S01 on 2026-11-10
    p = hn.post(
        f"/wards/{w}/periods", {"start_date": "2026-11-09", "end_date": "2026-11-15"}
    ).json()
    assert (
        hn.post(
            f"/wards/{w}/periods/{p['id']}/rosters",
            {
                "expected_version": 0,
                "cells": {
                    "S01": ["休", "N", "休", "休", "休", "休", "休"],
                    "S02": ["A", "A", "休", "休", "休", "休", "休"],
                },
            },
        ).status_code
        == 201
    )
    assert (
        hn.post(
            f"/wards/{w}/periods/{p['id']}/publish", {"expected_version": 1, "version": 1}
        ).status_code
        == 200
    )

    # Ingest gate attendance punch for the SAME S01 night shift on 2026-11-10
    r_att = nd.post(
        "/integrations/attendance/punches",
        {
            "delivery_id": "att-p112-001",
            "punches": [
                {
                    "external_punch_id": "P-NIGHT-001",
                    "external_emp_no": "EMP001",
                    "shift_code": "N",
                    "clock_in_at": "2026-11-10T22:00:00+08:00",
                    "clock_out_at": "2026-11-11T06:00:00+08:00",
                    "is_night": True,
                    "night_allowance_eligible": True,
                }
            ],
        },
    )
    assert r_att.status_code == 200, r_att.text

    # Both plan and actual rows remain in work_hour_entry for reconciliation
    cals = owner.execute(
        "SELECT caliber, id FROM work_hour_entry "
        "WHERE tenant_id = %s AND ward_id = %s AND staff_id = %s "
        "AND work_date = '2026-11-10' AND night_allowance_eligible = true AND NOT is_superseded",
        (env["tenant"], env["ward"], env["s1"]),
    ).fetchall()
    cal_map = {str(r[0]): str(r[1]) for r in cals}
    assert set(cal_map) == {"plan", "actual"}

    # Generate night allowance claim -> STRICTLY 1 item (winning actual entry, single 12000 cents!)
    claim = hn.post(
        "/hours-payroll/night-claims/generate",
        {"ward_id": w, "settlement_month": "2026-11"},
    )
    assert claim.status_code == 200, claim.text
    body = claim.json()
    assert body["total_night_count"] == 1
    assert len(body["items"]) == 1
    assert body["total_base_amount_cents"] == 12000
    assert body["total_payable_amount_cents"] == 12000
    assert body["items"][0]["work_hour_entry_id"] == cal_map["actual"]


def test_p1_12_shift_end_date_cross_midnight_dedup_across_all_calibers(
    client: TestClient, owner: psycopg.Connection
) -> None:
    """P1-12(P2): Under shift_end_date attribution, published_plan + manual_supplement +
    actual_attendance for the same cross-midnight night shift collapse to strictly 1 item."""
    env = _seed_ward_env(owner)
    w = str(env["ward"])
    hn = Api(client, env["hn_tok"])
    nd = Api(client, env["nd_tok"])

    assert (
        nd.put(
            "/hours-payroll/rules",
            {
                "scope_level": "ward",
                "scope_id": w,
                "cross_midnight_attribution": "shift_end_date",
            },
        ).status_code
        == 200
    )

    # Publish cross-midnight night shift on 2026-11-30 (attributed to 2026-12-01 -> 2026-12)
    p = hn.post(
        f"/wards/{w}/periods", {"start_date": "2026-11-30", "end_date": "2026-12-06"}
    ).json()
    assert (
        hn.post(
            f"/wards/{w}/periods/{p['id']}/rosters",
            {
                "expected_version": 0,
                "cells": {
                    "S01": ["N", "休", "休", "休", "休", "休", "休"],
                    "S02": ["A", "休", "休", "休", "休", "休", "休"],
                },
            },
        ).status_code
        == 201
    )
    assert (
        hn.post(
            f"/wards/{w}/periods/{p['id']}/publish", {"expected_version": 1, "version": 1}
        ).status_code
        == 200
    )

    # Add adjusted manual_supplement for the same 2026-11-30 cross-midnight night shift
    r_sup = hn.post(
        "/hours-payroll/entries/supplement",
        {
            "ward_id": w,
            "staff_id": str(env["s1"]),
            "work_date": "2026-11-30",
            "caliber": "adjusted",
            "source_kind": "manual_supplement",
            "source_entity_id": "sup-cross-1130",
            "shift_code": "N",
            "workload_minutes": 480,
            "performance_minutes": 480,
            "is_night": True,
            "night_allowance_eligible": True,
            "is_cross_midnight": True,
        },
    )
    assert r_sup.status_code in (200, 201), r_sup.text

    # Add gate attendance punch for the same 2026-11-30 22:00 -> 2026-12-01 06:00 night shift
    r_att = nd.post(
        "/integrations/attendance/punches",
        {
            "delivery_id": "att-cross-end-date-1",
            "punches": [
                {
                    "external_punch_id": "P-CROSS-END-1",
                    "external_emp_no": "EMP001",
                    "shift_code": "N",
                    "clock_in_at": "2026-11-30T22:00:00+08:00",
                    "clock_out_at": "2026-12-01T06:00:00+08:00",
                    "is_night": True,
                    "night_allowance_eligible": True,
                }
            ],
        },
    )
    assert r_att.status_code == 200, r_att.text

    # Generate 2026-12 claim -> STRICTLY 1 item (actual_attendance wins over adjusted & plan!)
    claim = hn.post(
        "/hours-payroll/night-claims/generate", {"ward_id": w, "settlement_month": "2026-12"}
    )
    assert claim.status_code == 200, claim.text
    body = claim.json()
    assert body["total_night_count"] == 1
    assert len(body["items"]) == 1
    assert body["total_base_amount_cents"] == 12000
    att_whe = owner.execute(
        "SELECT id FROM work_hour_entry "
        "WHERE tenant_id = %s AND source_kind = 'actual_attendance' "
        "AND source_entity_id = 'P-CROSS-END-1'",
        (env["tenant"],),
    ).fetchone()
    assert att_whe is not None and body["items"][0]["work_hour_entry_id"] == str(att_whe[0])


def test_p1_13_settled_month_oncall_resync_is_strictly_noop(
    client: TestClient, owner: psycopg.Connection
) -> None:
    """P1-13: Open-month oncall handover -> settle month -> resync -> 0 new hours/deltas."""
    env = _seed_ward_env(owner)
    w = str(env["ward"])
    dh = Api(client, env["dh_tok"])
    hn = Api(client, env["hn_tok"])
    nd = Api(client, env["nd_tok"])

    # Create & handover on-call event in open month 2026-11 (60 min)
    d_res = dh.post(
        "/oncall/definitions",
        {
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": str(env["dept"]),
            "name": "二值",
            "shift_code": "二值",
            "default_segments": [{"start": "18:00", "end": "08:00", "day_offset": 0}],
        },
    ).json()
    assert (
        dh.put(
            f"/oncall/definitions/{d_res['id']}/rotation",
            {
                "expected_version": d_res["version"],
                "members": [{"staff_id": str(env["s1"]), "sort_order": 0}],
            },
        ).status_code
        == 200
    )
    s_res = dh.post(
        "/oncall/schedules",
        {"definition_id": d_res["id"], "duty_date": "2026-11-12", "staff_id": str(env["s1"])},
    ).json()
    assert (
        dh.post(
            "/oncall/schedules/publish",
            {
                "tier": "oncall_tier2",
                "scope_level": "department",
                "scope_id": str(env["dept"]),
                "date_from": "2026-11-12",
                "date_to": "2026-11-12",
            },
        ).status_code
        == 200
    )
    ev = dh.post(
        "/oncall/events",
        {
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": s_res["id"],
            "called_at": "2026-11-12T20:00:00+08:00",
            "call_reason": "急诊",
        },
    ).json()
    assert (
        dh.post(
            f"/oncall/events/{ev['id']}/arrive",
            {"arrived_at": "2026-11-12T20:10:00+08:00", "expected_version": 1},
        ).status_code
        == 200
    )
    assert (
        dh.post(
            f"/oncall/events/{ev['id']}/handover",
            {"handed_over_at": "2026-11-12T21:10:00+08:00", "expected_version": 2},
        ).status_code
        == 200
    )

    # Settle & freeze 2026-11
    c = hn.post(
        "/hours-payroll/night-claims/generate", {"ward_id": w, "settlement_month": "2026-11"}
    ).json()
    c = hn.post(
        f"/hours-payroll/night-claims/{c['id']}/submit", {"expected_version": c["version"]}
    ).json()
    c = nd.post(
        f"/hours-payroll/night-claims/{c['id']}/approve", {"expected_version": c["version"]}
    ).json()
    c = nd.post(
        f"/hours-payroll/night-claims/{c['id']}/settle", {"expected_version": c["version"]}
    ).json()
    assert c["status"] == "settled"

    # Resync whole month 2026-11 after freeze -> MUST be strict no_op with 0 new hours and 0 deltas!
    r_resync = nd.post("/hours-payroll/entries/sync-oncall", {"ward_id": w, "month": "2026-11"})
    assert r_resync.status_code == 200, r_resync.text
    res = r_resync.json()
    assert res["created_entries"] == 0
    assert res["created_deltas"] == 0
    assert res["no_op_count"] == 1

    # Verify DB totals across 2026-11 and 2026-12: exactly 1 entry (60 min), 0 deltas!
    nov_sum = owner.execute(
        "SELECT count(*), coalesce(sum(workload_minutes), 0) FROM work_hour_entry "
        "WHERE tenant_id = %s AND ward_id = %s AND settlement_month = '2026-11'",
        (env["tenant"], env["ward"]),
    ).fetchone()
    assert nov_sum == (1, 60)
    delta_cnt = owner.execute(
        "SELECT count(*) FROM settlement_delta_record WHERE tenant_id = %s AND ward_id = %s",
        (env["tenant"], env["ward"]),
    ).fetchone()
    assert delta_cnt == (0,)

    # Also verify P1-13(P2): a late-handover oncall delta targeting 2026-12 returns the stored
    # target_month ('2026-12') and minutes even AFTER 2026-12 is later settled!
    s_late = dh.post(
        "/oncall/schedules",
        {"definition_id": d_res["id"], "duty_date": "2026-11-13", "staff_id": str(env["s1"])},
    ).json()
    assert (
        dh.post(
            "/oncall/schedules/publish",
            {
                "tier": "oncall_tier2",
                "scope_level": "department",
                "scope_id": str(env["dept"]),
                "date_from": "2026-11-13",
                "date_to": "2026-11-13",
            },
        ).status_code
        == 200
    )
    ev_late = dh.post(
        "/oncall/events",
        {
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": s_late["id"],
            "called_at": "2026-11-13T20:00:00+08:00",
            "call_reason": "冻结后延迟交接",
        },
    ).json()
    assert (
        dh.post(
            f"/oncall/events/{ev_late['id']}/arrive",
            {"arrived_at": "2026-11-13T20:05:00+08:00", "expected_version": 1},
        ).status_code
        == 200
    )
    assert (
        dh.post(
            f"/oncall/events/{ev_late['id']}/handover",
            {"handed_over_at": "2026-11-13T20:35:00+08:00", "expected_version": 2},
        ).status_code
        == 200
    )

    # Settle 2026-12 (which carries ev_late's 30-min delta)
    c12 = hn.post(
        "/hours-payroll/night-claims/generate", {"ward_id": w, "settlement_month": "2026-12"}
    ).json()
    c12 = hn.post(
        f"/hours-payroll/night-claims/{c12['id']}/submit", {"expected_version": c12["version"]}
    ).json()
    c12 = nd.post(
        f"/hours-payroll/night-claims/{c12['id']}/approve", {"expected_version": c12["version"]}
    ).json()
    c12 = nd.post(
        f"/hours-payroll/night-claims/{c12['id']}/settle", {"expected_version": c12["version"]}
    ).json()
    assert c12["status"] == "settled"

    # Re-invoking sync_oncall_handover_work_hours for ev_late MUST return existing_delta
    # pointing to its original target_month '2026-12' (NOT '2027-01') with minutes=30!
    with owner.transaction():
        owner.execute("SELECT set_config('app.tenant_id', %s, true)", (str(env["tenant"]),))
        owner.execute("SELECT set_config('app.actor_role', 'nursing_dept', true)")
        owner.execute("SELECT set_config('app.actor_user_id', %s, true)", (str(env["nd_id"]),))
        owner.execute("SELECT set_config('app.write_ward_ids', %s, true)", (w,))
        res_row = owner.execute(
            "SELECT sync_oncall_handover_work_hours(%s) AS res", (ev_late["id"],)
        ).fetchone()
    assert res_row is not None
    assert res_row[0]["action"] == "existing_delta"
    assert res_row[0]["target_month"] == "2026-12"
    assert res_row[0]["minutes"] == 30


def test_p1_14_settlement_rejects_unattached_delta_and_serializes_concurrent_writes(
    client: TestClient, owner: psycopg.Connection, cluster: LocalCluster
) -> None:
    """P1-14: Settle refuses to close when unattached pending deltas exist (409
    CLAIM_STALE_NEEDS_REGENERATE); dual-connection concurrency serializes on ward+month lock."""
    env = _seed_ward_env(owner)
    w = str(env["ward"])
    hn = Api(client, env["hn_tok"])
    nd = Api(client, env["nd_tok"])

    # Seed 1 night shift in 2026-11, generate -> submit -> approve -> settle 2026-11
    whe_nov = uuid.uuid4()
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-11-10', '2026-11', 'actual', 'actual_attendance', "
        "'P-NOV-1', 'att:P-NOV-1', 'N', 480, 480, true, true, %s)",
        (whe_nov, env["tenant"], env["ward"], env["s1"], env["ward"], env["nd_id"]),
    )
    c11 = hn.post(
        "/hours-payroll/night-claims/generate", {"ward_id": w, "settlement_month": "2026-11"}
    ).json()
    c11 = hn.post(
        f"/hours-payroll/night-claims/{c11['id']}/submit", {"expected_version": c11["version"]}
    ).json()
    c11 = nd.post(
        f"/hours-payroll/night-claims/{c11['id']}/approve", {"expected_version": c11["version"]}
    ).json()
    c11 = nd.post(
        f"/hours-payroll/night-claims/{c11['id']}/settle", {"expected_version": c11["version"]}
    ).json()
    assert c11["status"] == "settled"

    # Generate, submit, and approve 2026-12 claim (status='approved', not mutable)
    c12 = hn.post(
        "/hours-payroll/night-claims/generate", {"ward_id": w, "settlement_month": "2026-12"}
    ).json()
    c12 = hn.post(
        f"/hours-payroll/night-claims/{c12['id']}/submit", {"expected_version": c12["version"]}
    ).json()
    c12 = nd.post(
        f"/hours-payroll/night-claims/{c12['id']}/approve", {"expected_version": c12["version"]}
    ).json()
    assert c12["status"] == "approved"

    # Now a settled-month correction arrives against 2026-11 -> targets 2026-12 as 'pending'
    r_corr = hn.post(
        "/hours-payroll/deltas/correction",
        {
            "ward_id": w,
            "staff_id": str(env["s1"]),
            "original_month": "2026-11",
            "original_record_id": str(whe_nov),
            "original_record_kind": "work_hour_entry",
            "delta_kind": "night_allowance",
            "delta_amount_cents": 2000,
            "reason": "审批后新到补差",
            "correction_key": "p114-late-delta",
        },
    )
    assert r_corr.status_code == 201, r_corr.text
    assert r_corr.json()["delta"]["status"] == "pending"

    # Attempting to settle 2026-12 MUST fail with 409 CLAIM_STALE_NEEDS_REGENERATE!
    assert_problem(
        nd.post(
            f"/hours-payroll/night-claims/{c12['id']}/settle",
            {"expected_version": c12["version"]},
        ),
        409,
        "CLAIM_STALE_NEEDS_REGENERATE",
    )

    # Recovery: reject approved claim -> regenerate (attaches delta) -> submit -> approve -> settle
    c12 = nd.post(
        f"/hours-payroll/night-claims/{c12['id']}/reject",
        {"expected_version": c12["version"], "review_note": "退回归集新差额"},
    ).json()
    c12 = hn.post(
        "/hours-payroll/night-claims/generate", {"ward_id": w, "settlement_month": "2026-12"}
    ).json()
    assert c12["total_delta_amount_cents"] == 2000
    c12 = hn.post(
        f"/hours-payroll/night-claims/{c12['id']}/submit", {"expected_version": c12["version"]}
    ).json()
    c12 = nd.post(
        f"/hours-payroll/night-claims/{c12['id']}/approve", {"expected_version": c12["version"]}
    ).json()
    c12 = nd.post(
        f"/hours-payroll/night-claims/{c12['id']}/settle", {"expected_version": c12["version"]}
    ).json()
    assert c12["status"] == "settled"
    assert all(d["status"] == "settled" for d in c12["deltas"])

    # Dual-connection real concurrency check on 2027-01:
    # Conn A holds shared ward+month lock and transitions 2027-01 claim to 'settled';
    # Conn B concurrently attempts to insert a work_hour_entry into 2027-01 -> blocks until A
    # commits and then MUST fail with SQLSTATE 42501 (never sneaks past settlement freeze!).
    claim_jan_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO night_allowance_claim "
        "(id, tenant_id, ward_id, settlement_month, status, created_by) "
        "VALUES (%s, %s, %s, '2027-01', 'approved', %s)",
        (claim_jan_id, env["tenant"], env["ward"], env["nd_id"]),
    )

    dsn = cluster.dsn(OWNER_ROLE, DBNAME)
    a_locked = threading.Event()
    b_result: dict[str, Any] = {}

    def _conn_b_insert() -> None:
        a_locked.wait(timeout=5)
        with psycopg.connect(dsn) as conn_b:
            try:
                conn_b.execute(
                    "INSERT INTO work_hour_entry "
                    "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, "
                    "settlement_month, caliber, source_kind, source_entity_id, "
                    "idempotency_key, shift_code, workload_minutes, performance_minutes, "
                    "is_night, night_allowance_eligible, created_by) "
                    "VALUES (%s, %s, %s, %s, %s, '2027-01-10', '2027-01', 'actual', "
                    "'actual_attendance', 'P-RACE-1', 'att:P-RACE-1', 'N', 480, 480, "
                    "true, true, %s)",
                    (
                        uuid.uuid4(),
                        env["tenant"],
                        env["ward"],
                        env["s1"],
                        env["ward"],
                        env["nd_id"],
                    ),
                )
                conn_b.commit()
                b_result["ok"] = True
            except psycopg.Error as exc:
                b_result["sqlstate"] = exc.sqlstate
                conn_b.rollback()

    t_b = threading.Thread(target=_conn_b_insert)
    t_b.start()
    with psycopg.connect(dsn) as conn_a:
        conn_a.execute(
            "SELECT pg_catalog.pg_advisory_xact_lock("
            "pg_catalog.hashtextextended(%s::text || ':' || %s::text || ':2027-01', 0))",
            (str(env["tenant"]), str(env["ward"])),
        )
        a_locked.set()
        time.sleep(0.25)  # Give Conn B time to hit the trigger & block on the shared lock
        conn_a.execute(
            "UPDATE night_allowance_claim "
            "SET status = 'settled', settled_by = %s, settled_at = now() WHERE id = %s",
            (env["nd_id"], claim_jan_id),
        )
        conn_a.commit()
    t_b.join(timeout=10)
    assert b_result.get("sqlstate") == "42501", f"Expected 42501 freeze block, got {b_result}"


def test_p1_15_correction_verifies_original_record_and_comp_leave_expiry_non_negative(
    client: TestClient, owner: psycopg.Connection
) -> None:
    """P1-15: Settled correction verifies original record authenticity (422),
    and comp-leave FIFO remaining_minutes prevents expired batches from going negative."""
    env = _seed_ward_env(owner)
    w = str(env["ward"])
    hn = Api(client, env["hn_tok"])
    nd = Api(client, env["nd_tok"])

    # Seed settled 2026-11 with real work_hour_entry for S01 & S02, plus 2026-10 for S01
    whe_s1_nov = uuid.uuid4()
    whe_s2_nov = uuid.uuid4()
    whe_s1_oct = uuid.uuid4()
    for wid, sid, wdate, smonth, ek in (
        (whe_s1_nov, env["s1"], "2026-11-10", "2026-11", "e-s1-nov"),
        (whe_s2_nov, env["s2"], "2026-11-10", "2026-11", "e-s2-nov"),
        (whe_s1_oct, env["s1"], "2026-10-10", "2026-10", "e-s1-oct"),
    ):
        owner.execute(
            "INSERT INTO work_hour_entry "
            "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
            "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
            "workload_minutes, performance_minutes, is_night, night_allowance_eligible, "
            "created_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, 'actual', 'actual_attendance', "
            "%s, %s, 'N', 480, 480, true, true, %s)",
            (
                wid,
                env["tenant"],
                env["ward"],
                sid,
                env["ward"],
                wdate,
                smonth,
                ek,
                ek,
                env["nd_id"],
            ),
        )
    owner.execute(
        "INSERT INTO night_allowance_claim "
        "(id, tenant_id, ward_id, settlement_month, status, settled_by, settled_at, created_by) "
        "VALUES (%s, %s, %s, '2026-11', 'settled', %s, now(), %s)",
        (uuid.uuid4(), env["tenant"], env["ward"], env["nd_id"], env["nd_id"]),
    )

    base_corr = {
        "ward_id": w,
        "staff_id": str(env["s1"]),
        "original_month": "2026-11",
        "original_record_kind": "work_hour_entry",
        "delta_kind": "night_allowance",
        "delta_amount_cents": 1500,
        "reason": "校验测试",
    }
    # 1) Fabricated UUID -> 422 INVALID_ORIGINAL_RECORD
    assert_problem(
        hn.post(
            "/hours-payroll/deltas/correction",
            {**base_corr, "original_record_id": str(uuid.uuid4()), "correction_key": "fake-id"},
        ),
        422,
        "INVALID_ORIGINAL_RECORD",
    )
    # 2) Wrong staff's record -> 422 INVALID_ORIGINAL_RECORD
    assert_problem(
        hn.post(
            "/hours-payroll/deltas/correction",
            {**base_corr, "original_record_id": str(whe_s2_nov), "correction_key": "wrong-staff"},
        ),
        422,
        "INVALID_ORIGINAL_RECORD",
    )
    # 3) Wrong month's record -> 422 INVALID_ORIGINAL_RECORD
    assert_problem(
        hn.post(
            "/hours-payroll/deltas/correction",
            {**base_corr, "original_record_id": str(whe_s1_oct), "correction_key": "wrong-month"},
        ),
        422,
        "INVALID_ORIGINAL_RECORD",
    )
    # 4) Valid matching record -> 201
    r_ok = hn.post(
        "/hours-payroll/deltas/correction",
        {**base_corr, "original_record_id": str(whe_s1_nov), "correction_key": "valid-rec"},
    )
    assert r_ok.status_code == 201, r_ok.text

    # Part B: Comp-leave FIFO remaining_minutes expiry (old expires -> new -> redeem -> re-expire)
    assert (
        nd.put(
            "/hours-payroll/rules",
            {
                "scope_level": "ward",
                "scope_id": w,
                "comp_mode": "standard_hours",
                "standard_day_minutes": 480,
                "comp_rounding_unit_minutes": 60,
                "comp_expiry_days": 30,
            },
        ).status_code
        == 200
    )

    # 1. Old batch A: +480m on 2026-05-01 (expires 2026-05-31)
    r_a = hn.post(
        "/hours-payroll/comp-leave/accrue",
        {
            "ward_id": w,
            "staff_id": str(env["s1"]),
            "settlement_month": "2026-05",
            "excess_minutes": 480,
            "as_of_date": "2026-05-01",
            "idempotency_key": "batch-A",
        },
    )
    assert r_a.status_code in (200, 201) and r_a.json()["balance_minutes"] == 480

    # 2. Expire old batch A as of 2026-06-01 -> balance 0
    r_exp1 = hn.post(
        "/hours-payroll/comp-leave/expire",
        {"ward_id": w, "as_of_date": "2026-06-01", "staff_id": str(env["s1"])},
    )
    assert r_exp1.status_code == 200 and r_exp1.json()["total_expired_minutes"] == 480

    # 3. New batch B: +480m on 2026-06-02 (expires 2026-07-02)
    r_b = hn.post(
        "/hours-payroll/comp-leave/accrue",
        {
            "ward_id": w,
            "staff_id": str(env["s1"]),
            "settlement_month": "2026-06",
            "excess_minutes": 480,
            "as_of_date": "2026-06-02",
            "idempotency_key": "batch-B",
        },
    )
    assert r_b.status_code in (200, 201) and r_b.json()["balance_minutes"] == 480

    # 4. Redeem 480m -> consumes batch B (MUST skip expired batch A!) -> balance 0
    r_red = hn.post(
        "/hours-payroll/comp-leave/redeem",
        {
            "ward_id": w,
            "staff_id": str(env["s1"]),
            "settlement_month": "2026-06",
            "redeem_minutes": 480,
            "idempotency_key": "redeem-B",
        },
    )
    assert r_red.status_code in (200, 201) and r_red.json()["balance_minutes"] == 0

    # 5. Re-run expire as of 2026-07-05 -> MUST expire 0 minutes and keep balance == 0 (never -480!)
    r_exp2 = hn.post(
        "/hours-payroll/comp-leave/expire",
        {"ward_id": w, "as_of_date": "2026-07-05", "staff_id": str(env["s1"])},
    )
    assert r_exp2.status_code == 200
    assert r_exp2.json()["expired_count"] == 0
    assert r_exp2.json()["total_expired_minutes"] == 0

    bal_row = owner.execute(
        "SELECT coalesce(sum(delta_minutes), 0) FROM comp_leave_ledger "
        "WHERE tenant_id = %s AND staff_id = %s",
        (env["tenant"], env["s1"]),
    ).fetchone()
    assert bal_row == (0,)


def test_p1_16_concurrent_incremental_performance_push_no_double_count(
    client: TestClient, owner: psycopg.Connection
) -> None:
    """P1-16: Two concurrent incremental performance pushes export single-count total."""
    env = _seed_ward_env(owner)
    w = str(env["ward"])

    # Seed actual night shift + approved claim (12000 cents)
    whe_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-11-10', '2026-11', 'actual', 'actual_attendance', "
        "'P-CONC-1', 'att:P-CONC-1', 'N', 480, 480, true, true, %s)",
        (whe_id, env["tenant"], env["ward"], env["s1"], env["ward"], env["nd_id"]),
    )
    claim_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO night_allowance_claim "
        "(id, tenant_id, ward_id, settlement_month, status, total_night_count, "
        "total_base_amount_cents, total_delta_amount_cents, total_payable_amount_cents, "
        "created_by) "
        "VALUES (%s, %s, %s, '2026-11', 'approved', 1, 12000, 0, 12000, %s)",
        (claim_id, env["tenant"], env["ward"], env["nd_id"]),
    )
    owner.execute(
        "INSERT INTO night_allowance_claim_item "
        "(id, tenant_id, ward_id, claim_id, settlement_month, staff_id, staff_ward_id, "
        "duty_date, shift_code, work_hour_entry_id, standard_id, standard_version, "
        "unit_amount_cents, amount_cents) "
        "VALUES (%s, %s, %s, %s, '2026-11', %s, %s, '2026-11-10', 'N', %s, %s, 1, 12000, 12000)",
        (
            uuid.uuid4(),
            env["tenant"],
            env["ward"],
            claim_id,
            env["s1"],
            env["ward"],
            whe_id,
            env["std_id"],
        ),
    )

    barrier = threading.Barrier(2)

    def _push(batch_key: str) -> dict[str, Any]:
        barrier.wait(timeout=5)
        resp = client.post(
            f"{API}/integrations/performance/push",
            json={
                "batch_key": batch_key,
                "settlement_month": "2026-11",
                "scope_level": "ward",
                "scope_id": w,
                "caliber": "actual_attendance",
                "push_mode": "incremental_delta",
            },
            headers=_hdr(env["nd_tok"]),
        )
        assert resp.status_code == 200, resp.text
        return resp.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_push, "conc-perf-batch-A")
        f2 = pool.submit(_push, "conc-perf-batch-B")
        r1, r2 = f1.result(), f2.result()

    statuses = sorted([r1["status"], r2["status"]])
    assert statuses == ["empty_no_delta", "pushed"]
    assert r1["total_allowance_cents"] + r2["total_allowance_cents"] == 12000
    assert r1["total_workload_minutes"] + r2["total_workload_minutes"] == 480

    # Also verify persisted payload_json sums strictly equal single-count 12000 cents!
    payload_rows = owner.execute(
        "SELECT payload_json FROM performance_push_batch "
        "WHERE tenant_id = %s AND batch_key IN ('conc-perf-batch-A', 'conc-perf-batch-B')",
        (env["tenant"],),
    ).fetchall()
    assert len(payload_rows) == 2
    payload_allowance_sum = sum(
        int(it["payload"].get("amount_cents", 0))
        for (pj,) in payload_rows
        for it in (pj.get("items") or [])
        if it.get("item_kind") == "night_allowance_item"
    )
    assert payload_allowance_sum == 12000


def test_p1_17_lost_lease_worker_cannot_delete_new_worker_period_lock(
    owner: psycopg.Connection, app_dsn: str
) -> None:
    """P1-17: Stale Worker A failing after losing lease to Worker B leaves B's job and
    solve_period_lock completely intact for both single-ward and joint solve jobs."""
    env = _seed_ward_env(owner)
    t, w, dept, hn = env["tenant"], env["ward"], env["dept"], env["hn_id"]

    # 1) Single-ward solve_job owned by worker-B with active solve_period_lock
    p1 = uuid.uuid4()
    si1 = uuid.uuid4()
    job1 = uuid.uuid4()
    owner.execute(
        "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date) "
        "VALUES (%s, %s, %s, '2026-11-09', '2026-11-15')",
        (p1, t, w),
    )
    owner.execute(
        "INSERT INTO solve_input "
        "(id, tenant_id, ward_id, period_id, rule_set_version, config_version, requests_version, "
        "fingerprint, problem) VALUES (%s, %s, %s, %s, 1, 1, 1, 'fp1', '{}'::jsonb)",
        (si1, t, w, p1),
    )
    owner.execute(
        "INSERT INTO solve_job "
        "(id, tenant_id, ward_id, period_id, input_id, base_roster_version, status, "
        "worker_id, lease_until, requested_by, options) "
        "VALUES (%s, %s, %s, %s, %s, 0, 'running', 'worker-B', "
        "now() + interval '5 minutes', %s, '{}'::jsonb)",
        (job1, t, w, p1, si1, hn),
    )
    owner.execute(
        "INSERT INTO solve_period_lock (tenant_id, ward_id, period_id, owner_kind, owner_job_id) "
        "VALUES (%s, %s, %s, 'single', %s)",
        (t, w, p1, job1),
    )

    # 2) Joint solve job owned by worker-B with active solve_period_lock
    p2 = uuid.uuid4()
    jjob = uuid.uuid4()
    owner.execute(
        "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date) "
        "VALUES (%s, %s, %s, '2026-11-16', '2026-11-22')",
        (p2, t, w),
    )
    owner.execute(
        "INSERT INTO joint_solve_job "
        "(id, tenant_id, department_id, start_date, end_date, status, worker_id, lease_until, "
        "fingerprint, problem, requested_by) "
        "VALUES (%s, %s, %s, '2026-11-16', '2026-11-22', 'running', 'worker-B', "
        "now() + interval '5 minutes', 'fpj', '{}'::jsonb, %s)",
        (jjob, t, dept, env["dh_id"]),
    )
    owner.execute(
        "INSERT INTO solve_period_lock (tenant_id, ward_id, period_id, owner_kind, owner_job_id) "
        "VALUES (%s, %s, %s, 'joint', %s)",
        (t, w, p2, jjob),
    )

    settings = privacy_settings(app_dsn)
    db = Database(settings.database_dsn)
    db.open()
    try:
        stale_worker = Worker(db, worker_id="worker-A")
        stale_worker._fail(job1, t, w)
        stale_worker._fail_joint(jjob, t, dept, (w,))
    finally:
        db.close()

    # Worker B's single & joint jobs AND locks MUST remain untouched!
    assert owner.execute(
        "SELECT status, worker_id FROM solve_job WHERE id = %s", (job1,)
    ).fetchone() == (
        "running",
        "worker-B",
    )
    assert owner.execute(
        "SELECT count(*) FROM solve_period_lock WHERE period_id = %s AND owner_job_id = %s",
        (p1, job1),
    ).fetchone() == (1,)
    assert owner.execute(
        "SELECT status, worker_id FROM joint_solve_job WHERE id = %s", (jjob,)
    ).fetchone() == ("running", "worker-B")
    assert owner.execute(
        "SELECT count(*) FROM solve_period_lock WHERE period_id = %s AND owner_job_id = %s",
        (p2, jjob),
    ).fetchone() == (1,)


def test_p1_18_monthly_json_and_excel_include_oncall_assignments(
    client: TestClient, owner: psycopg.Connection
) -> None:
    """P1-18(b): Monthly JSON (display_cells + assignments) and .xlsx export render both
    'primary + oncall' (e.g. 'A + 备班') and on-call-only days (e.g. '二值')."""
    env = _seed_ward_env(owner)
    w = str(env["ward"])
    dh = Api(client, env["dh_tok"])

    p = dh.post(
        f"/wards/{w}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()
    pid = p["id"]

    # Save multi-assignment roster:
    # S01 on 2026-12-07: primary A + standby 备班
    # S02 on 2026-12-08: oncall_tier2 二值 ONLY (no primary shift on 12-08!)
    r_save = dh.post(
        f"/wards/{w}/periods/{pid}/rosters",
        {
            "expected_version": 0,
            "assignments": [
                {
                    "staff": "S01",
                    "date": "2026-12-07",
                    "slot": "primary",
                    "shift_code": "A",
                    "service_scope": {"level": "ward", "id": w},
                },
                {
                    "staff": "S01",
                    "date": "2026-12-07",
                    "slot": "standby",
                    "shift_code": "备班",
                    "service_scope": {"level": "ward", "id": w},
                },
                {
                    "staff": "S02",
                    "date": "2026-12-08",
                    "slot": "oncall_tier2",
                    "shift_code": "二值",
                    "service_scope": {"level": "department", "id": str(env["dept"])},
                },
            ],
        },
    )
    assert r_save.status_code == 201, r_save.text

    # Monthly JSON
    m_resp = dh.get(f"/wards/{w}/rosters/monthly?month=2026-12")
    assert m_resp.status_code == 200, m_resp.text
    m_data = m_resp.json()
    idx_dec7 = m_data["dates"].index("2026-12-07")
    idx_dec8 = m_data["dates"].index("2026-12-08")
    assert m_data["display_cells"]["S01"][idx_dec7] == "A + 备班"
    assert m_data["display_cells"]["S02"][idx_dec8] == "二值"
    assert {(a["staff"], a["date"], a["shift_code"]) for a in m_data["assignments"]} == {
        ("S01", "2026-12-07", "备班"),
        ("S02", "2026-12-08", "二值"),
    }

    # Monthly Excel export
    x_resp = dh.get(f"/wards/{w}/rosters/monthly/export.xlsx?month=2026-12")
    assert x_resp.status_code == 200, x_resp.text
    wb = openpyxl.load_workbook(io.BytesIO(x_resp.content))
    ws_grid = wb.worksheets[0]
    grid_rows = {}
    for row in ws_grid.iter_rows(min_row=3, values_only=True):
        code = str(row[1])
        grid_rows[code] = ["" if v is None else str(v) for v in row[2 : 2 + len(m_data["dates"])]]
    assert grid_rows["S01"][idx_dec7] == "A + 备班"
    assert grid_rows["S02"][idx_dec8] == "二值"


def test_golden_financial_conservation_end_to_end(
    client: TestClient, owner: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Golden financial conservation test: single nurse S01, single night shift N (480 min, ¥120)
    + single 3-min on-call -> plan -> gate punch -> claim -> freeze -> resync -> concurrent push."""
    env = _seed_ward_env(owner)
    w = str(env["ward"])
    hn = Api(client, env["hn_tok"])
    dh = Api(client, env["dh_tok"])
    nd = Api(client, env["nd_tok"])

    # Step 1: Publish week with 1 night shift N for S01 on 2026-11-10 (plan: 480 min)
    p = hn.post(
        f"/wards/{w}/periods", {"start_date": "2026-11-09", "end_date": "2026-11-15"}
    ).json()
    assert (
        hn.post(
            f"/wards/{w}/periods/{p['id']}/rosters",
            {
                "expected_version": 0,
                "cells": {
                    "S01": ["休", "N", "休", "休", "休", "休", "休"],
                    "S02": ["休", "休", "休", "休", "休", "休", "休"],
                },
            },
        ).status_code
        == 201
    )
    assert (
        hn.post(
            f"/wards/{w}/periods/{p['id']}/publish", {"expected_version": 1, "version": 1}
        ).status_code
        == 200
    )

    # Step 2: Gate punch for the SAME S01 night shift on 2026-11-10 (actual: 480 min)
    assert (
        nd.post(
            "/integrations/attendance/punches",
            {
                "delivery_id": "golden-att-001",
                "punches": [
                    {
                        "external_punch_id": "GOLD-P-1",
                        "external_emp_no": "EMP001",
                        "shift_code": "N",
                        "clock_in_at": "2026-11-10T22:00:00+08:00",
                        "clock_out_at": "2026-11-11T06:00:00+08:00",
                        "is_night": True,
                        "night_allowance_eligible": True,
                    }
                ],
            },
        ).status_code
        == 200
    )

    # Step 3: Real-time 3-min on-call event for S01 on 2026-11-12 (actual: 3 min)
    d_res = dh.post(
        "/oncall/definitions",
        {
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": str(env["dept"]),
            "name": "黄金二值",
            "shift_code": "二值",
            "default_segments": [{"start": "18:00", "end": "08:00", "day_offset": 0}],
        },
    ).json()
    assert (
        dh.put(
            f"/oncall/definitions/{d_res['id']}/rotation",
            {
                "expected_version": d_res["version"],
                "members": [{"staff_id": str(env["s1"]), "sort_order": 0}],
            },
        ).status_code
        == 200
    )
    s_res = dh.post(
        "/oncall/schedules",
        {"definition_id": d_res["id"], "duty_date": "2026-11-12", "staff_id": str(env["s1"])},
    ).json()
    assert (
        dh.post(
            "/oncall/schedules/publish",
            {
                "tier": "oncall_tier2",
                "scope_level": "department",
                "scope_id": str(env["dept"]),
                "date_from": "2026-11-12",
                "date_to": "2026-11-12",
            },
        ).status_code
        == 200
    )
    ev = dh.post(
        "/oncall/events",
        {
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": s_res["id"],
            "called_at": "2026-11-12T20:00:00+08:00",
            "call_reason": "黄金链路",
        },
    ).json()
    monkeypatch.setattr(
        oncall_domain, "_now_shanghai", lambda: datetime.fromisoformat("2026-11-12T20:02:00+08:00")
    )
    assert (
        client.post(
            f"{API}/oncall/events/{ev['id']}/arrive",
            json={"arrived_at": None, "expected_version": 1},
            headers=_hdr(env["n1_tok"], idem=True, channel="h5"),
        ).status_code
        == 200
    )
    monkeypatch.setattr(
        oncall_domain, "_now_shanghai", lambda: datetime.fromisoformat("2026-11-12T20:05:00+08:00")
    )
    r_ho = client.post(
        f"{API}/oncall/events/{ev['id']}/handover",
        json={"handed_over_at": None, "expected_version": 2},
        headers=_hdr(env["n1_tok"], idem=True, channel="h5"),
    )
    assert r_ho.status_code == 200 and r_ho.json()["actual_on_duty_minutes"] == 3

    # Step 4: Generate -> Submit -> Approve -> Settle 2026-11 claim (strictly 1 item, 12000 cents!)
    c = hn.post(
        "/hours-payroll/night-claims/generate", {"ward_id": w, "settlement_month": "2026-11"}
    ).json()
    assert c["total_night_count"] == 1
    assert c["total_payable_amount_cents"] == 12000
    c = hn.post(
        f"/hours-payroll/night-claims/{c['id']}/submit", {"expected_version": c["version"]}
    ).json()
    c = nd.post(
        f"/hours-payroll/night-claims/{c['id']}/approve", {"expected_version": c["version"]}
    ).json()
    c = nd.post(
        f"/hours-payroll/night-claims/{c['id']}/settle", {"expected_version": c["version"]}
    ).json()
    assert c["status"] == "settled"

    # Step 5: Re-sync on-call AND published period after freeze -> strictly 0 new hours, 0 deltas!
    r_oc = nd.post("/hours-payroll/entries/sync-oncall", {"ward_id": w, "month": "2026-11"}).json()
    assert r_oc["created_entries"] == 0 and r_oc["created_deltas"] == 0 and r_oc["no_op_count"] == 1
    r_pub_resync = nd.post(
        "/hours-payroll/entries/sync-published", {"ward_id": w, "period_id": p["id"]}
    ).json()
    assert r_pub_resync["created_count"] == 0
    assert owner.execute(
        "SELECT count(*) FROM settlement_delta_record WHERE tenant_id = %s", (env["tenant"],)
    ).fetchone() == (0,)

    # Step 6: Concurrent incremental performance push -> single-count 12000 cents & 483 min!
    barrier = threading.Barrier(2)

    def _push_golden(key: str) -> dict[str, Any]:
        barrier.wait(timeout=5)
        resp = client.post(
            f"{API}/integrations/performance/push",
            json={
                "batch_key": key,
                "settlement_month": "2026-11",
                "scope_level": "ward",
                "scope_id": w,
                "caliber": "actual_attendance",
                "push_mode": "incremental_delta",
            },
            headers=_hdr(env["nd_tok"]),
        )
        assert resp.status_code == 200, resp.text
        return resp.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_push_golden, "golden-perf-1")
        f2 = pool.submit(_push_golden, "golden-perf-2")
        b1, b2 = f1.result(), f2.result()
    assert sorted([b1["status"], b2["status"]]) == ["empty_no_delta", "pushed"]
    assert b1["total_allowance_cents"] + b2["total_allowance_cents"] == 12000
    assert b1["total_workload_minutes"] + b2["total_workload_minutes"] == 483
    assert b1["total_performance_minutes"] + b2["total_performance_minutes"] == 483
