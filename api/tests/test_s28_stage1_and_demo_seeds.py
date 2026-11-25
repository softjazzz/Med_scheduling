"""S28 (1C) T1.2: Stage-1 E2E (1A + 1B + 1C), Route-A public validation bridge, and SaaS demo seeds.

Covers:
- AC-05: 2-campus / same-dept 2-ward / cross-dept 1-ward topology, ward_general_30 seeded via
  public API, snapshot determinism & privacy, Route-A public /validate & /rosters bridge
  (valid primary+tier2, valid standby-only without false T01, cross-midnight 07:59 overlap
  rejected), legacy cells overwrite -> 409 LEGACY_CELLS_WRITE_LOSSY, and RBAC/privacy bounds.
- AC-06: GET /demo-seeds (3 seeds) with /ward-templates unchanged (4 templates), POST
  apply-demo-seed with code_only=True/False, audit privacy, statistics + xlsx, solver 0 hard
  violations on ward_general_30 and clinic_outpatient_12 (2-segment combo shift), and guards
  (409 WARD_NOT_EMPTY across all 4 tables, 409 VERSION_CONFLICT, 403 ROLE_FORBIDDEN).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import psycopg
import pytest
from conftest import Api, World, assert_problem
from fastapi.testclient import TestClient
from nsched_engine.benchmarks.procurement import (
    WARD30_HISTORY_END,
    WARD30_HISTORY_START,
    WARD30_HORIZON_END,
    WARD30_HORIZON_START,
    ward30_witness_roster,
)
from nsched_engine.check import evaluate
from nsched_engine.problem import fingerprint, parse_problem
from nsched_engine.solve import SolveOptions, solve

from nsched_api import admin
from nsched_api.db import connect_dicts
from nsched_api.domain.rosters import period_dates
from nsched_api.domain.snapshot import build as build_snapshot
from nsched_api.routes.periods import load_period

EXPECTED_DEMO_SEEDS = ["ward_general_30", "icu_dual_ward_26", "clinic_outpatient_12"]
EXPECTED_WARD_TEMPLATES = ["apn", "long_day_night", "apcn", "icu"]

SHIFT_NC = {
    "code": "NC",
    "display_name": "跨夜主班",
    "color": "#531dab",
    "state": "work",
    "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
    "paid_minutes": 600,
    "tags": ["night"],
}
SHIFT_SB_SAFE = {
    "code": "SB",
    "display_name": "病区备班",
    "color": "#13c2c2",
    "state": "work",
    "segments": [{"start": "08:00", "end": "12:00", "day_offset": 1}],
    "paid_minutes": 0,
    "tags": ["standby"],
    "counts_as_work_day": False,
    "counts_as_rest_day": False,
}
SHIFT_SB_OVERLAP = {
    "code": "SBO",
    "display_name": "重叠备班",
    "color": "#08979c",
    "state": "work",
    "segments": [{"start": "07:59", "end": "12:00", "day_offset": 1}],
    "paid_minutes": 0,
    "tags": ["standby"],
    "counts_as_work_day": False,
    "counts_as_rest_day": False,
}
SHIFT_T2 = {
    "code": "T2",
    "display_name": "大科二值",
    "color": "#722ed1",
    "state": "work",
    "segments": [{"start": "18:00", "end": "08:00", "day_offset": 0}],
    "paid_minutes": 0,
    "tags": ["oncall_tier2"],
    "counts_as_work_day": False,
    "counts_as_rest_day": False,
}


def _build_snapshot_with_dict_conn(
    owner: psycopg.Connection, ward_id: uuid.UUID, period_id: uuid.UUID
) -> Any:
    info = owner.info
    dsn = f"host={info.host} port={info.port} user={info.user} dbname={info.dbname}"
    with connect_dicts(dsn) as conn:
        period_row = load_period(conn, ward_id, period_id)
        return build_snapshot(conn, ward_id, period_row)


def _witness_primary_assignments() -> list[dict[str, Any]]:
    witness = ward30_witness_roster()
    return [
        {
            "staff": staff_id,
            "date": day.isoformat(),
            "slot": "primary",
            "shift_code": code,
        }
        for (staff_id, day), code in sorted(witness.items())
    ]


def test_ac05_stage1_e2e_route_a_bridge_and_rbac(
    owner: psycopg.Connection, client: TestClient
) -> None:
    """AC-05: 1A + 1B + 1C E2E through public APIs with Route-A validation bridge."""
    tenant = admin.create_tenant(owner, "S28合成医院")
    campus_a = admin.create_site(owner, tenant, "CAMPUS_A", "本部院区")
    campus_b = admin.create_site(owner, tenant, "CAMPUS_B", "东院区")

    dept_med = admin.create_department(owner, tenant, "DEPT_MED", "内科大科", campus_a)
    dept_surg = admin.create_department(owner, tenant, "DEPT_SURG", "外科大科", campus_a)
    dept_east = admin.create_department(owner, tenant, "DEPT_EAST", "东院大科", campus_b)

    ward_a1 = admin.create_ward(
        owner, tenant, "MED1", "内科一区", [campus_a], department_id=dept_med
    )
    ward_a2 = admin.create_ward(
        owner, tenant, "MED2", "内科二区", [campus_a], department_id=dept_med
    )
    ward_b1 = admin.create_ward(
        owner, tenant, "SURG1", "外科一区", [campus_a], department_id=dept_surg
    )
    ward_c1 = admin.create_ward(
        owner, tenant, "EAST1", "东院一区", [campus_b], department_id=dept_east
    )

    nursing_uid = admin.create_user(owner, tenant, "护理部主任", "nursing_dept")
    dept_head_uid = admin.create_user(
        owner,
        tenant,
        "大科护士长",
        "dept_head_nurse",
        [ward_a1, ward_a2],
    )
    admin.grant_org_scope(
        owner, tenant, dept_head_uid, "department", dept_med, "write", granted_by=nursing_uid
    )
    dept_head_api = Api(client, admin.issue_token(owner, dept_head_uid))

    # Seed ward_a1 via public API with ward_general_30 (includes 14d history + ledger_opening)
    seeded = dept_head_api.post(
        f"/wards/{ward_a1}/apply-demo-seed",
        {
            "seed_id": "ward_general_30",
            "code_only": True,
            "expected_config_version": 0,
            "expected_rule_set_version": 0,
        },
    )
    assert seeded.status_code == 201, seeded.text
    seed_body = seeded.json()
    period_id = uuid.UUID(seed_body["period_id"])
    history_period_id = uuid.UUID(seed_body["history_period_id"])

    # Link a normal nurse user to one seeded staff member in ward_a1
    staff_rows = dept_head_api.get(f"/wards/{ward_a1}/staff").json()
    target_staff = next(s for s in staff_rows if s["code"] == "W30-03")
    nurse_uid = admin.create_user(
        owner,
        tenant,
        "普通护士",
        "nurse",
        [ward_a1],
        staff_id=uuid.UUID(target_staff["id"]),
    )
    nurse_api = Api(client, admin.issue_token(owner, nurse_uid))

    # Add Route-A shifts (SB, SBO, T2, NC) and an extra nurse W30-31 for standby-only check
    for shift in (SHIFT_NC, SHIFT_SB_SAFE, SHIFT_SB_OVERLAP, SHIFT_T2):
        r = dept_head_api.post(f"/wards/{ward_a1}/shift-types", shift)
        assert r.status_code == 201, r.text
    extra_staff = dept_head_api.post(
        f"/wards/{ward_a1}/staff",
        {
            "code": "W30-31",
            "employee_no": "DEMO-031",
            "name": "N2-31",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    )
    assert extra_staff.status_code == 201, extra_staff.text

    # (1) Snapshot build: deterministic fingerprint, has history.tail + history.ledgers, no PII
    snap1 = _build_snapshot_with_dict_conn(owner, ward_a1, period_id)
    snap2 = _build_snapshot_with_dict_conn(owner, ward_a1, period_id)
    parsed1 = parse_problem(snap1.problem)
    parsed2 = parse_problem(snap2.problem)
    assert parsed1.ok and parsed1.problem is not None
    assert parsed2.ok and parsed2.problem is not None
    assert fingerprint(parsed1.problem) == fingerprint(parsed2.problem)
    assert len(snap1.problem["history"]["tail"]) == 30 * 14
    assert "nights" in snap1.problem["history"]["ledgers"]
    assert len(snap1.problem["history"]["ledgers"]["nights"]) >= 30
    snap_json = json.dumps(snap1.problem, ensure_ascii=False)
    for forbidden in ("phone", "pregnancy", "lactation", "DEMO-001", "演示护士"):
        assert forbidden not in snap_json

    # (2a) Valid multi-assignment draft: primary A + dept-level T2, and standby-only (no primary)
    horizon_days = [d.isoformat() for d in period_dates(WARD30_HORIZON_START, WARD30_HORIZON_END)]
    witness_assignments = _witness_primary_assignments()
    # Find a rotating nurse with primary 'A' on day 0 (2026-10-28)
    day0 = horizon_days[0]
    nurse_with_a = next(
        a["staff"] for a in witness_assignments if a["date"] == day0 and a["shift_code"] == "A"
    )
    valid_assignments: list[dict[str, Any]] = [
        *witness_assignments,
        # Primary A (08:00-16:00) + dept-level T2 (18:00-08:00) on day 0
        {
            "staff": nurse_with_a,
            "date": day0,
            "slot": "oncall_tier2",
            "shift_code": "T2",
            "service_scope": {"level": "department", "id": str(dept_med)},
        },
        # W30-31: standby-only on day 0 (no primary -> no T01), rest on days 1..6
        {
            "staff": "W30-31",
            "date": day0,
            "slot": "standby",
            "shift_code": "SB",
            "service_scope": {"level": "ward", "id": str(ward_a1)},
        },
        *[
            {"staff": "W30-31", "date": d, "slot": "primary", "shift_code": "休"}
            for d in horizon_days[1:]
        ],
    ]

    val_ok = dept_head_api.post(
        f"/wards/{ward_a1}/periods/{period_id}/rosters/validate",
        {"base_version": 0, "assignments": valid_assignments},
    )
    assert val_ok.status_code == 200, val_ok.text
    assert val_ok.json()["hard_violations"] == 0, val_ok.json()["violations"]

    saved_ok = dept_head_api.post(
        f"/wards/{ward_a1}/periods/{period_id}/rosters",
        {"expected_version": 0, "assignments": valid_assignments, "note": "s28 valid multi"},
    )
    assert saved_ok.status_code == 201, saved_ok.text
    assert saved_ok.json()["hard_violations"] == 0
    assert saved_ok.json()["publishable"] is True
    v1 = saved_ok.json()["version"]

    # (2b) Cross-midnight 07:59 overlap: NC (22:00-08:00) + SBO (07:59-12:00, day_offset=1)
    overlap_assignments: list[dict[str, Any]] = [
        *witness_assignments,
        {"staff": "W30-31", "date": day0, "slot": "primary", "shift_code": "NC"},
        {
            "staff": "W30-31",
            "date": day0,
            "slot": "standby",
            "shift_code": "SBO",
            "service_scope": {"level": "ward", "id": str(ward_a1)},
        },
        *[
            {"staff": "W30-31", "date": d, "slot": "primary", "shift_code": "休"}
            for d in horizon_days[1:]
        ],
    ]
    val_bad = dept_head_api.post(
        f"/wards/{ward_a1}/periods/{period_id}/rosters/validate",
        {"base_version": v1, "assignments": overlap_assignments},
    )
    assert val_bad.status_code == 200, val_bad.text
    bad_body = val_bad.json()
    assert bad_body["hard_violations"] >= 1
    assert any(v["rule_id"] == "route_a.overlap" for v in bad_body["violations"]), bad_body

    saved_bad = dept_head_api.post(
        f"/wards/{ward_a1}/periods/{period_id}/rosters",
        {"expected_version": v1, "assignments": overlap_assignments, "note": "s28 overlap"},
    )
    assert saved_bad.status_code == 201, saved_bad.text
    assert saved_bad.json()["hard_violations"] >= 1
    assert saved_bad.json()["publishable"] is False
    v2 = saved_bad.json()["version"]

    # (3) Legacy cells-only write overwriting multi-assignment draft -> 409 LEGACY_CELLS_WRITE_LOSSY
    fetched = dept_head_api.get(f"/wards/{ward_a1}/periods/{period_id}/rosters/{v2}").json()
    legacy_resp = dept_head_api.post(
        f"/wards/{ward_a1}/periods/{period_id}/rosters",
        {"expected_version": v2, "cells": fetched["cells"]},
    )
    assert_problem(legacy_resp, 409, "LEGACY_CELLS_WRITE_LOSSY")

    # (4) RBAC & privacy boundaries
    assert dept_head_api.get(f"/wards/{ward_a1}").status_code == 200
    assert dept_head_api.get(f"/wards/{ward_a2}").status_code == 200
    assert_problem(dept_head_api.get(f"/wards/{ward_b1}"), 403, "WARD_FORBIDDEN")
    assert_problem(dept_head_api.get(f"/wards/{ward_c1}"), 403, "WARD_FORBIDDEN")

    # Nurse reading published history roster & statistics: no labels, phone, pregnancy, paid_minutes
    nurse_roster = nurse_api.get(f"/wards/{ward_a1}/periods/{history_period_id}/rosters/1")
    assert nurse_roster.status_code == 200, nurse_roster.text
    for item in nurse_roster.json()["assignments"]:
        assert "paid_minutes" not in item
        assert "scheduled_minutes" in item

    nurse_stats = nurse_api.get(
        f"/wards/{ward_a1}/statistics",
        params={"from": WARD30_HISTORY_START.isoformat(), "to": WARD30_HISTORY_END.isoformat()},
    )
    assert nurse_stats.status_code == 200, nurse_stats.text
    for s_metrics in nurse_stats.json()["staff"].values():
        assert "paid_minutes" not in s_metrics
        assert "scheduled_minutes" in s_metrics

    nurse_staff_list = nurse_api.get(f"/wards/{ward_a1}/staff")
    assert nurse_staff_list.status_code == 200, nurse_staff_list.text
    for row in nurse_staff_list.json():
        assert "labels" not in row
        if row["code"] != "W30-03":
            assert "phone" not in row
            assert "pregnancy_lactation" not in row

    assert_problem(
        nurse_api.post(
            f"/wards/{ward_a1}/periods/{period_id}/rosters/validate",
            {"base_version": v1, "cells": fetched["cells"]},
        ),
        403,
        "ROLE_FORBIDDEN",
    )


def test_ac06_demo_seeds_catalog_and_ward_templates_unchanged(head: Api) -> None:
    """AC-06: GET /demo-seeds returns 3 seeds; GET /ward-templates still returns 4 templates."""
    seeds_resp = head.get("/demo-seeds")
    assert seeds_resp.status_code == 200, seeds_resp.text
    seeds = seeds_resp.json()
    assert [s["id"] for s in seeds] == EXPECTED_DEMO_SEEDS
    for item in seeds:
        for key in (
            "id",
            "name",
            "track",
            "staff_count",
            "horizon_days",
            "supports_code_only",
            "synthetic_notice",
        ):
            assert key in item
        assert item["supports_code_only"] is True

    tpl_resp = head.get("/ward-templates")
    assert tpl_resp.status_code == 200, tpl_resp.text
    assert [t["id"] for t in tpl_resp.json()] == EXPECTED_WARD_TEMPLATES


@pytest.mark.parametrize(
    ("seed_id", "expected_staff", "has_history"),
    [
        ("ward_general_30", 30, True),
        ("icu_dual_ward_26", 26, False),
        ("clinic_outpatient_12", 12, False),
    ],
)
def test_ac06_apply_demo_seed_code_only_and_solve(
    owner: psycopg.Connection,
    client: TestClient,
    seed_id: str,
    expected_staff: int,
    has_history: bool,
) -> None:
    """AC-06: apply each demo seed with default code_only=True, verify privacy, stats, and solve."""
    tenant = admin.create_tenant(owner, f"演示医院-{seed_id}")
    ward_id = admin.create_ward(owner, tenant, "W1", f"演示科室-{seed_id}")
    head_uid = admin.create_user(owner, tenant, "护士长", "head_nurse", [ward_id])
    head_api = Api(client, admin.issue_token(owner, head_uid))

    resp = head_api.post(
        f"/wards/{ward_id}/apply-demo-seed",
        {"seed_id": seed_id},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["seed_id"] == seed_id
    assert body["code_only"] is True
    assert body["is_synthetic_demo"] is True
    assert body["staff_created"] == expected_staff
    assert body["shift_types_created"] >= 5
    assert body["config_version"] == 1
    assert body["rule_set_version"] == 1
    assert body["period_id"]
    if has_history:
        assert body["history_period_id"] is not None
    else:
        assert body["history_period_id"] is None

    # Staff naming: "{level}-{idx:02d}", employee_no "DEMO-{idx:03d}", phone=None, no pregnancy
    staff = head_api.get(f"/wards/{ward_id}/staff").json()
    assert len(staff) == expected_staff
    for idx, member in enumerate(staff, start=1):
        level = next(lbl for lbl in member["labels"] if lbl in ("N0", "N1", "N2", "N3", "N4"))
        assert member["name"] == f"{level}-{idx:02d}"
        assert member["employee_no"] == f"DEMO-{idx:03d}"
        assert member["phone"] is None

    preg_count = owner.execute(
        "SELECT count(*) FROM staff_pregnancy_lactation WHERE ward_id = %s",
        (ward_id,),
    ).fetchone()
    assert preg_count is not None and preg_count[0] == 0

    # Audit event recorded without names or employee_no
    audit_row = owner.execute(
        "SELECT action, detail FROM audit_event "
        "WHERE ward_id = %s AND action = 'ward.apply_demo_seed'",
        (ward_id,),
    ).fetchone()
    assert audit_row is not None
    detail_str = json.dumps(audit_row[1], ensure_ascii=False)
    assert seed_id in detail_str
    assert "DEMO-" not in detail_str
    assert "演示护士" not in detail_str

    # Statistics + xlsx & solver check on ward_general_30
    if seed_id == "ward_general_30":
        stats_resp = head_api.get(
            f"/wards/{ward_id}/statistics",
            params={"from": "2026-10-01", "to": "2026-10-31"},
        )
        assert stats_resp.status_code == 200, stats_resp.text
        stats_body = stats_resp.json()
        assert len(stats_body["periods"]) == 1
        assert stats_body["periods"][0]["published"] is True
        assert "nights" in stats_body["ledgers"]

        xlsx_resp = head_api.get(
            f"/wards/{ward_id}/statistics.xlsx",
            params={"from": "2026-10-01", "to": "2026-10-31"},
        )
        assert xlsx_resp.status_code == 200
        assert xlsx_resp.content[:2] == b"PK"

    # Solver check on ward_general_30 and clinic_outpatient_12
    if seed_id in ("ward_general_30", "clinic_outpatient_12"):
        if seed_id == "clinic_outpatient_12":
            shifts = head_api.get(f"/wards/{ward_id}/shift-types").json()
            assert any(len(s["segments"]) == 2 for s in shifts)
        period_uuid = uuid.UUID(body["period_id"])
        snap = _build_snapshot_with_dict_conn(owner, ward_id, period_uuid)
        parsed = parse_problem(snap.problem)
        assert parsed.ok and parsed.problem is not None
        res = solve(parsed.problem, SolveOptions(time_limit_s=15))
        assert res.status in ("optimal", "feasible", "time_limit")
        assert res.roster is not None
        assert len(evaluate(parsed.problem, res.roster).violations) == 0


def test_ac06_apply_demo_seed_code_only_false_and_guards(
    owner: psycopg.Connection, client: TestClient, head: Api, nurse: Api, world: World
) -> None:
    """AC-06: code_only=False naming, WARD_NOT_EMPTY, VERSION_CONFLICT, ROLE_FORBIDDEN."""
    # Nurse forbidden
    assert_problem(
        nurse.post(f"/wards/{world.ward}/apply-demo-seed", {"seed_id": "clinic_outpatient_12"}),
        403,
        "ROLE_FORBIDDEN",
    )

    # Version conflict on non-zero expected versions
    assert_problem(
        head.post(
            f"/wards/{world.ward}/apply-demo-seed",
            {
                "seed_id": "clinic_outpatient_12",
                "expected_config_version": 1,
                "expected_rule_set_version": 0,
            },
        ),
        409,
        "VERSION_CONFLICT",
    )
    assert_problem(
        head.post(
            f"/wards/{world.ward}/apply-demo-seed",
            {
                "seed_id": "clinic_outpatient_12",
                "expected_config_version": 0,
                "expected_rule_set_version": 1,
            },
        ),
        409,
        "VERSION_CONFLICT",
    )

    # Apply with code_only=False
    applied = head.post(
        f"/wards/{world.ward}/apply-demo-seed",
        {"seed_id": "clinic_outpatient_12", "code_only": False},
    )
    assert applied.status_code == 201, applied.text
    assert applied.json()["code_only"] is False
    staff = head.get(f"/wards/{world.ward}/staff").json()
    assert len(staff) == 12
    for idx, member in enumerate(staff, start=1):
        assert member["name"] == f"演示护士{idx:02d}"
        assert member["employee_no"] == f"DEMO-{idx:03d}"
        assert member["phone"] is None

    # Repeat apply on non-empty ward -> 409 WARD_NOT_EMPTY (matching current versions)
    assert_problem(
        head.post(
            f"/wards/{world.ward}/apply-demo-seed",
            {
                "seed_id": "clinic_outpatient_12",
                "expected_config_version": 1,
                "expected_rule_set_version": 1,
            },
        ),
        409,
        "WARD_NOT_EMPTY",
    )

    # Guard each of the 4 non-empty tables independently:
    # staff, shift_type, schedule_period, ledger_opening
    for table_case in ("staff", "shift_type", "schedule_period", "ledger_opening"):
        w_id = admin.create_ward(owner, world.tenant, f"G_{table_case[:6]}", f"守卫-{table_case}")
        u_id = admin.create_user(owner, world.tenant, f"护长-{table_case}", "head_nurse", [w_id])
        w_api = Api(client, admin.issue_token(owner, u_id))
        if table_case == "staff":
            r = w_api.post(
                f"/wards/{w_id}/staff",
                {"employee_no": "X1", "name": "已有护士", "labels": ["N2"]},
            )
            assert r.status_code == 201
            exp_cfg = 1
        elif table_case == "shift_type":
            r = w_api.post(f"/wards/{w_id}/shift-types", SHIFT_SB_SAFE)
            assert r.status_code == 201
            exp_cfg = 1
        elif table_case == "schedule_period":
            r = w_api.post(
                f"/wards/{w_id}/periods",
                {"start_date": "2026-11-02", "end_date": "2026-11-08"},
            )
            assert r.status_code == 201
            exp_cfg = 0
        else:
            owner.execute(
                "INSERT INTO ledger_opening "
                "(tenant_id, ward_id, ledger_key, staff_code, count, as_of) "
                "VALUES (%s, %s, 'nights', 'S001', 3, '2026-10-13')",
                (world.tenant, w_id),
            )
            exp_cfg = 0

        assert_problem(
            w_api.post(
                f"/wards/{w_id}/apply-demo-seed",
                {
                    "seed_id": "clinic_outpatient_12",
                    "expected_config_version": exp_cfg,
                    "expected_rule_set_version": 0,
                },
            ),
            409,
            "WARD_NOT_EMPTY",
        )
