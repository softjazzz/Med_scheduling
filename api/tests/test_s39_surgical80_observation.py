"""S39 T1 (AC-01, AC-02): 80-nurse 4-ward surgical observation contract & isomorphic 4-ward API."""

from __future__ import annotations

import json
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import psycopg
from conftest import Api
from nsched_engine.benchmarks.procurement import (
    EXPECTED_TIMING_POINT_KEYS,
    build_surgical80_s39_joint_problem,
    scenario_sha256,
)
from nsched_engine.problem import fingerprint, parse_problem

from nsched_api import admin
from nsched_api.db import Database
from nsched_api.worker import Worker

REPO_ROOT = Path(__file__).resolve().parents[2]
OBSERVATION_PATH = REPO_ROOT / "docs" / "results" / "s39-surgical80-4wards-observation.json"

SHIFT_A = {
    "code": "A",
    "display_name": "白班",
    "color": "#1677ff",
    "state": "work",
    "segments": [{"start": "08:00", "end": "16:00"}],
    "paid_minutes": 480,
    "tags": ["day"],
    "is_night": False,
}
SHIFT_N = {
    "code": "N",
    "display_name": "跨夜一值",
    "color": "#722ed1",
    "state": "work",
    "segments": [{"start": "22:00", "end": "08:00"}],
    "paid_minutes": 600,
    "tags": ["night"],
    "is_night": True,
}
SHIFT_POST_N = {
    "code": "夜下",
    "display_name": "夜下",
    "color": "#d3adf7",
    "state": "rest",
    "segments": [],
    "paid_minutes": 0,
    "tags": ["post_night"],
    "counts_as_work_day": False,
    "counts_as_rest_day": False,
    "is_night": False,
}
SHIFT_OFF = {
    "code": "休",
    "display_name": "休息",
    "color": "#52c41a",
    "state": "rest",
    "segments": [],
    "paid_minutes": 0,
    "tags": ["off"],
    "counts_as_work_day": False,
    "counts_as_rest_day": True,
    "is_night": False,
}
SURG_SHIFTS = (SHIFT_A, SHIFT_N, SHIFT_POST_N, SHIFT_OFF)


def test_s39_surgical80_observation_artifact_contract() -> None:
    """Validate frozen 80-nurse 4-ward JSON artifact, timing <= 120s, and anti-drift fingerprint."""
    assert OBSERVATION_PATH.exists(), f"Missing S39 observation artifact: {OBSERVATION_PATH}"
    report = json.loads(OBSERVATION_PATH.read_text(encoding="utf-8"))

    assert report["schema_version"] == "s39-surgical80-4wards-observation/v1"
    assert report["source"] == "synthetic_dev_benchmark"
    assert report["source_kind"] == "dev_synthetic_assumption"
    assert report["synthetic_dev_fixture"] is True
    assert report["hospital_formal_acceptance"] is False
    assert (
        isinstance(report["timing_boundary_note"], str) and len(report["timing_boundary_note"]) > 20
    )

    assert report["staff_count"] == 80
    assert report["horizon_days"] == 14
    assert [w["id"] for w in report["wards"]] == ["SURG-1", "SURG-2", "SURG-3", "SURG-4"]
    assert report["status"] in ("optimal", "feasible", "time_limit")
    assert report["publishable"] is True
    assert report["independent_hard_violations"] == 0
    assert report["coverage_aggregate_consistent"] is True
    assert report["department_total_floor"] == 38
    assert report["min_department_daily_coverage"] >= 38
    assert report["pregnancy_restricted_night_or_t2_count"] == 0

    timings = report["timing_points_s"]
    assert set(timings.keys()) == set(EXPECTED_TIMING_POINT_KEYS)
    for key in EXPECTED_TIMING_POINT_KEYS:
        val = timings[key]
        assert isinstance(val, (int, float)) and val >= 0.0, f"Invalid timing {key}={val}"
    assert timings["end_to_end_wall_s"] <= 120.0
    assert report["within_120s_budget"] is True

    expected_constraints = {
        "night_interval_48h",
        "monthly_night_cap_8_with_external_dedup",
        "daily_work_minutes_cap_720",
        "dept_min_headcount_floor",
        "mentor_1_to_2_and_intern_excluded",
        "pregnancy_restriction_window",
    }
    verified = report["verified_shared_constraints"]
    assert set(verified.keys()) == expected_constraints
    assert all(verified[k] is True for k in expected_constraints), verified

    # Anti-drift: current builder must match the frozen scenario sha256 and problem fingerprint
    case = build_surgical80_s39_joint_problem()
    parsed = parse_problem(case.problem_payload)
    assert parsed.ok and parsed.problem is not None, parsed.issues
    assert scenario_sha256(case) == report["scenario_sha256"]
    assert fingerprint(parsed.problem) == report["problem_fingerprint"]


def test_s39_surgical80_isomorphic_4ward_public_joint_solve_api(
    owner: psycopg.Connection,
    client: Any,
    app_dsn: str,
) -> None:
    """Isomorphic 4-ward surgical joint solve via public API + Worker + independent validation."""
    tenant = admin.create_tenant(owner, "合成外科四病区联合验收医院")
    campus = admin.create_site(owner, tenant, "MAIN", "主院区")
    dept = admin.create_department(owner, tenant, "DEPT_SURG", "外科大科", campus)

    nursing_user = admin.create_user(owner, tenant, "合成护理部", "nursing_dept")
    dept_head = admin.create_user(owner, tenant, "合成外科科护士长", "dept_head_nurse")
    admin.grant_org_scope(owner, tenant, dept_head, "department", dept, "write")

    nursing_api = Api(client, admin.issue_token(owner, nursing_user))
    dept_api = Api(client, admin.issue_token(owner, dept_head))

    # Configure S29 tenant-level governance: 48h night interval, <=8 monthly nights,
    # <=720m daily work, 1:2 mentor capacity, pregnancy prohibition, independent duty, dept balance
    gov_resp = nursing_api.put(
        f"/rule-governance/scopes/tenant/{tenant}",
        {
            "expected_version": 0,
            "pregnancy_prohibition_enabled": True,
            "independent_duty_check_enabled": True,
            "department_load_balance_enabled": True,
            "emergency_tier2_tier3_enabled": False,
            "night_interval_hours": 48,
            "monthly_night_max": 8,
            "daily_work_minutes_max": 720,
            "mentor_capacity": 2,
        },
    )
    assert gov_resp.status_code in (200, 201), gov_resp.text

    start = date(2026, 12, 7)
    end = start + timedelta(days=6)
    ward_codes = ("SURG1", "SURG2", "SURG3", "SURG4")
    wards: list[dict[str, Any]] = []

    for idx, code in enumerate(ward_codes, start=1):
        wid = admin.create_ward(owner, tenant, code, f"外科{idx}病区", [campus], department_id=dept)
        head_uid = admin.create_user(owner, tenant, f"合成外科{idx}护长", "head_nurse", [wid])
        head_api = Api(client, admin.issue_token(owner, head_uid))

        for shift in SURG_SHIFTS:
            r = head_api.post(f"/wards/{wid}/shift-types", shift)
            assert r.status_code == 201, r.text

        # 6 nurses per ward (24 total across 4 wards):
        # 2 senior mentors (N4/N3), 1 pregnancy-restricted N2, 2 regular N2, 1 N0 intern
        staff_defs = [
            (f"W{idx}S1", "N4", True, ["N4", "senior"]),
            (f"W{idx}S2", "N3", True, ["N3", "senior"]),
            (f"W{idx}S3", "N2", False, ["N2"]),
            (f"W{idx}S4", "N2", False, ["N2"]),
            (f"W{idx}S5", "N2", False, ["N2"]),
            (f"W{idx}S6", "N0", False, ["N0", "intern", "no_night"]),
        ]
        staff_ids: dict[str, str] = {}
        for scode, _lvl, is_mentor, labels in staff_defs:
            rs = head_api.post(
                f"/wards/{wid}/staff",
                {
                    "code": scode,
                    "employee_no": f"E{scode}",
                    "name": f"护士{scode}",
                    "labels": labels,
                    "pools": ["rotating"],
                    "mentor_qualified": is_mentor,
                },
            )
            assert rs.status_code == 201, rs.text
            staff_ids[scode] = rs.json()["id"]

        # Record pregnancy restriction window for W{idx}S3
        preg_code = f"W{idx}S3"
        rp = head_api.post(
            f"/wards/{wid}/staff/{staff_ids[preg_code]}/pregnancy-lactation",
            {
                "status_type": "pregnancy",
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
            },
        )
        assert rp.status_code == 201, rp.text

        rules = [
            {
                "rule": {
                    "id": f"cov-{code.lower()}-a",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{code} 白班至少 1 名正式在岗",
                    "params": {"shifts": {"codes": ["A"]}, "min": 1},
                }
            },
            {
                "rule": {
                    "id": f"cov-{code.lower()}-n",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"{code} 夜班至少 1 名正式在岗",
                    "params": {"shifts": {"codes": ["N"]}, "min": 1},
                }
            },
            {
                "rule": {
                    "id": f"seq-{code.lower()}-n",
                    "template": "T05",
                    "priority": "hard",
                    "business_label": "夜班后夜下再休息",
                    "params": {
                        "kind": "sequence",
                        "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
                    },
                }
            },
        ]
        rr = head_api.put(f"/wards/{wid}/rule-set", {"expected_version": 0, "rules": rules})
        assert rr.status_code == 201, rr.text

        period_resp = head_api.post(
            f"/wards/{wid}/periods",
            {"start_date": start.isoformat(), "end_date": end.isoformat()},
        )
        assert period_resp.status_code == 201, period_resp.text

        wards.append(
            {
                "code": code,
                "ward_id": wid,
                "period_id": uuid.UUID(period_resp.json()["id"]),
                "head_api": head_api,
                "staff_ids": staff_ids,
                "float_staff_id": staff_ids[f"W{idx}S1"],
                "preg_code": preg_code,
            }
        )

    # Grant cross-ward support in a ring across all 4 wards
    for i, w in enumerate(wards):
        target = wards[(i + 1) % len(wards)]
        rg = dept_api.post(
            f"/departments/{dept}/support-wards",
            {
                "staff_id": w["float_staff_id"],
                "home_ward_id": str(w["ward_id"]),
                "support_ward_id": str(target["ward_id"]),
            },
        )
        assert rg.status_code == 201, rg.text

    # Enqueue 4-ward joint solve job via public API
    job_resp = dept_api.post(
        f"/departments/{dept}/joint-solve-jobs",
        {
            "ward_periods": [
                {"ward_id": str(w["ward_id"]), "period_id": str(w["period_id"])} for w in wards
            ],
            "department_load_balance_enabled": True,
            "time_limit_s": 30,
        },
    )
    assert job_resp.status_code == 202, job_resp.text
    job_id = uuid.UUID(job_resp.json()["id"])

    # Verify persisted joint snapshot injects all required shared constraint templates
    row = owner.execute(
        "SELECT problem FROM joint_solve_job WHERE id = %s",
        (job_id,),
    ).fetchone()
    assert row is not None
    problem_doc: dict[str, Any] = row[0]
    assert len(problem_doc["wards"]) == 4
    assert len(problem_doc["staff"]) == 24
    intern_members = [s for s in problem_doc["staff"] if "intern" in s.get("labels", [])]
    assert len(intern_members) == 4
    assert all(s.get("counts_for_coverage") is False for s in intern_members)

    snapshot_rules = problem_doc["rules"]
    templates = {r["template"] for r in snapshot_rules}
    assert {"T02", "T03", "T05", "T06", "T08", "T14"}.issubset(templates)
    assert any(
        r["template"] == "T05"
        and r["params"].get("kind") == "min_shift_interval"
        and r["params"].get("min_interval_hours") == 48
        for r in snapshot_rules
    )
    assert any(
        r["template"] == "T06"
        and r["params"].get("window") == "month"
        and r["params"].get("max") == 8
        for r in snapshot_rules
    )
    assert any(
        r["template"] == "T06"
        and r["params"].get("basis") == "minutes"
        and r["params"].get("window") == "day"
        and r["params"].get("max") == 720
        for r in snapshot_rules
    )
    assert any(
        r["template"] == "T08"
        and r["params"].get("mode") == "mentor"
        and r["params"].get("max_mentees_per_mentor") == 2
        for r in snapshot_rules
    )
    assert any(r["template"] == "T14" and r["priority"] == "dept_balance" for r in snapshot_rules)

    # Run real Worker solve
    db = Database(app_dsn)
    db.open()
    try:
        worker = Worker(db)
        assert worker.run_once() == job_id
    finally:
        db.close()

    status_resp = dept_api.get(f"/departments/{dept}/joint-solve-jobs/{job_id}")
    assert status_resp.status_code == 200, status_resp.text
    job_body = status_resp.json()
    assert job_body["status"] == "succeeded"
    assert job_body["result_status"] in ("optimal", "feasible")
    assert job_body["publishable"] is True
    assert len(job_body["wards"]) == 4
    assert all(w["adopted"] is True and w["stale_rejected"] is False for w in job_body["wards"])

    # Independently validate all 4 ward rosters and verify pregnancy-restricted nurses have 0 N/T2
    for w in wards:
        head_api = w["head_api"]
        rv = head_api.get(f"/wards/{w['ward_id']}/periods/{w['period_id']}/rosters/1")
        assert rv.status_code == 200, rv.text
        roster_ver = rv.json()
        assert roster_ver["source"] == "joint_solve"
        assert roster_ver["hard_violations"] == 0
        assert roster_ver["publishable"] is True

        preg_cells = roster_ver["cells"][w["preg_code"]]
        assert isinstance(preg_cells, list) and len(preg_cells) == 7
        assert all(shift not in ("N", "T2") for shift in preg_cells), preg_cells

        val = head_api.post(
            f"/wards/{w['ward_id']}/periods/{w['period_id']}/rosters/validate",
            {
                "base_version": 1,
                "cells": roster_ver["cells"],
                "assignments": roster_ver["assignments"],
            },
        )
        assert val.status_code == 200, val.text
        assert val.json()["hard_violations"] == 0
