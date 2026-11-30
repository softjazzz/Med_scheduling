"""S30 (2B) T5: API pure-function migration 0015, S29 governance snapshot wiring,
privacy non-bypass, cross-ward night aggregation, replacement dedup, and 0015 downgrade.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterator
from datetime import date
from typing import Any

import psycopg
import pytest
from alembic import command
from conftest import Api
from fastapi.testclient import TestClient

from nsched_api import admin, migrate
from nsched_api.db import connect_dicts
from nsched_api.domain.rule_governance import resolve_effective_governance
from nsched_api.domain.snapshot import build as build_snapshot
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster

IDENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")

SHIFT_DAY = {
    "code": "A",
    "display_name": "白班",
    "color": "#1677ff",
    "state": "work",
    "segments": [{"start": "08:00", "end": "16:00"}],
    "paid_minutes": 480,
    "tags": ["day"],
    "is_night": False,
}
SHIFT_LONG = {
    "code": "L13",
    "display_name": "超长班",
    "color": "#fa8c16",
    "state": "work",
    "segments": [{"start": "08:00", "end": "21:00"}],
    "paid_minutes": 780,
    "tags": ["day"],
    "is_night": False,
}
SHIFT_NIGHT = {
    "code": "N",
    "display_name": "夜班",
    "color": "#722ed1",
    "state": "work",
    "segments": [{"start": "22:00", "end": "08:00"}],
    "paid_minutes": 600,
    "tags": ["night"],
    "is_night": True,
}
SHIFT_NIGHT_EARLY = {
    "code": "NE",
    "display_name": "早接夜班",
    "color": "#531dab",
    "state": "work",
    "segments": [{"start": "07:59", "end": "15:59"}],
    "paid_minutes": 480,
    "tags": ["night"],
    "is_night": True,
}
SHIFT_NIGHT_EXACT = {
    "code": "NX",
    "display_name": "整点夜班",
    "color": "#391085",
    "state": "work",
    "segments": [{"start": "08:00", "end": "16:00"}],
    "paid_minutes": 480,
    "tags": ["night"],
    "is_night": True,
}
SHIFT_HIGH_RISK = {
    "code": "HR",
    "display_name": "高危班",
    "color": "#cf1322",
    "state": "work",
    "segments": [{"start": "08:00", "end": "16:00"}],
    "paid_minutes": 480,
    "tags": ["high_risk"],
    "is_night": False,
}
SHIFT_TIER2 = {
    "code": "T2",
    "display_name": "大科二值",
    "color": "#13c2c2",
    "state": "work",
    "segments": [{"start": "16:00", "end": "20:00"}],
    "paid_minutes": 0,
    "tags": ["oncall_tier2"],
    "is_night": False,
}
SHIFT_TIER3 = {
    "code": "T3",
    "display_name": "院区三值",
    "color": "#2f54eb",
    "state": "work",
    "segments": [{"start": "20:00", "end": "23:00"}],
    "paid_minutes": 0,
    "tags": ["oncall_tier3"],
    "is_night": False,
}
SHIFT_TIER3_NIGHT = {
    "code": "T3N",
    "display_name": "夜听三值",
    "color": "#1d39c4",
    "state": "work",
    "segments": [{"start": "22:00", "end": "06:00"}],
    "paid_minutes": 0,
    "tags": ["oncall_tier3", "night"],
    "is_night": True,
}
SHIFT_REST = {
    "code": "休",
    "display_name": "休息",
    "color": "#52c41a",
    "state": "rest",
    "segments": [],
    "paid_minutes": 0,
    "tags": ["rest"],
    "counts_as_work_day": False,
    "counts_as_rest_day": True,
    "is_night": False,
}


def _set_gucs(
    conn: psycopg.Connection[Any],
    *,
    tenant_id: uuid.UUID,
    read_ward_ids: list[uuid.UUID],
    write_ward_ids: list[uuid.UUID] | None = None,
    read_department_ids: list[uuid.UUID] | None = None,
    read_campus_ids: list[uuid.UUID] | None = None,
    actor_role: str = "head_nurse",
    actor_user_id: uuid.UUID | None = None,
) -> None:
    def _join(ids: list[uuid.UUID] | None) -> str:
        return ",".join(str(x) for x in (ids or ()))

    conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
    conn.execute("SELECT set_config('app.read_ward_ids', %s, true)", (_join(read_ward_ids),))
    conn.execute(
        "SELECT set_config('app.write_ward_ids', %s, true)",
        (_join(write_ward_ids if write_ward_ids is not None else read_ward_ids),),
    )
    conn.execute(
        "SELECT set_config('app.read_department_ids', %s, true)",
        (_join(read_department_ids),),
    )
    conn.execute(
        "SELECT set_config('app.read_campus_ids', %s, true)",
        (_join(read_campus_ids),),
    )
    conn.execute("SELECT set_config('app.actor_role', %s, true)", (actor_role,))
    if actor_user_id is not None:
        conn.execute("SELECT set_config('app.actor_user_id', %s, true)", (str(actor_user_id),))


@pytest.fixture
def isolated_0015_db(cluster: LocalCluster) -> Iterator[tuple[str, str, str]]:
    name = f"nsched_0015_{uuid.uuid4().hex[:12]}"
    cluster.create_database(name)
    try:
        url = cluster.url(OWNER_ROLE, name)
        migrate.upgrade(url, "0015")
        yield url, cluster.dsn(OWNER_ROLE, name), cluster.dsn(APP_ROLE, name)
    finally:
        cluster.drop_database(name)


def _setup_multi_campus_org(owner: psycopg.Connection, client: TestClient) -> dict[str, Any]:
    tenant = admin.create_tenant(owner, "合成三甲医院S30")
    campus_main = admin.create_site(owner, tenant, "MAIN", "本部院区")
    campus_east = admin.create_site(owner, tenant, "EAST", "东院区")
    dept_icu = admin.create_department(owner, tenant, "DEPT_ICU", "重症大科", campus_main)
    ward_a = admin.create_ward(
        owner, tenant, "ICU_A", "重症一区", [campus_main, campus_east], department_id=dept_icu
    )
    ward_b = admin.create_ward(
        owner, tenant, "ICU_B", "重症二区", [campus_main], department_id=dept_icu
    )

    user_nursing = admin.create_user(owner, tenant, "合成护理部", "nursing_dept")
    user_head_a = admin.create_user(owner, tenant, "合成一区护长", "head_nurse", [ward_a])
    user_head_b = admin.create_user(owner, tenant, "合成二区护长", "head_nurse", [ward_b])
    user_spec = admin.create_user(owner, tenant, "合成重症排班专员", "scheduler_specialist")
    admin.grant_org_scope(
        owner, tenant, user_spec, "department", dept_icu, "write", granted_by=user_nursing
    )

    nursing_api = Api(client, admin.issue_token(owner, user_nursing))
    head_a = Api(client, admin.issue_token(owner, user_head_a))
    head_b = Api(client, admin.issue_token(owner, user_head_b))
    spec_api = Api(client, admin.issue_token(owner, user_spec))

    for shift in (
        SHIFT_DAY,
        SHIFT_LONG,
        SHIFT_NIGHT,
        SHIFT_NIGHT_EARLY,
        SHIFT_NIGHT_EXACT,
        SHIFT_HIGH_RISK,
        SHIFT_TIER2,
        SHIFT_TIER3,
        SHIFT_TIER3_NIGHT,
        SHIFT_REST,
    ):
        resp = head_a.post(f"/wards/{ward_a}/shift-types", shift)
        assert resp.status_code == 201, resp.text
    assert (
        head_a.put(f"/wards/{ward_a}/rule-set", {"expected_version": 0, "rules": []}).status_code
        == 201
    )

    return {
        "tenant": tenant,
        "campus_main": campus_main,
        "campus_east": campus_east,
        "dept_icu": dept_icu,
        "ward_a": ward_a,
        "ward_b": ward_b,
        "user_nursing": user_nursing,
        "user_head_a": user_head_a,
        "user_head_b": user_head_b,
        "user_spec": user_spec,
        "nursing": nursing_api,
        "head_a": head_a,
        "head_b": head_b,
        "spec": spec_api,
    }


def _create_period(api: Api, ward_id: uuid.UUID, start: str, end: str) -> dict[str, Any]:
    resp = api.post(f"/wards/{ward_id}/periods", {"start_date": start, "end_date": end})
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_governance_inheritance_injects_switches_and_params_into_snapshot_and_validation(
    owner: psycopg.Connection, client: TestClient, app_dsn: str
) -> None:
    """S29 4 switches + 5 params inherited across tenant -> campus -> dept -> ward
    take effect in snapshot.build, validate, save, and solve-jobs.
    """
    org = _setup_multi_campus_org(owner, client)
    ward_a: uuid.UUID = org["ward_a"]
    head_a: Api = org["head_a"]
    nursing: Api = org["nursing"]

    # Seed 2 staff: S001 (regular, mentor_qualified=True), S002 (non-independent via no_night)
    r1 = head_a.post(
        f"/wards/{ward_a}/staff",
        {
            "code": "S001",
            "employee_no": "E1001",
            "name": "合成正式护士",
            "labels": ["N3"],
            "pools": ["rotating"],
            "mentor_qualified": True,
        },
    )
    assert r1.status_code == 201, r1.text
    r2 = head_a.post(
        f"/wards/{ward_a}/staff",
        {
            "code": "S002",
            "employee_no": "E1002",
            "name": "合成非独立护士",
            "labels": ["N0", "no_night"],
            "pools": ["rotating"],
        },
    )
    assert r2.status_code == 201, r2.text

    # Before any governance row exists, has_configured_row is False.
    with connect_dicts(app_dsn) as conn, conn.transaction():
        _set_gucs(
            conn,
            tenant_id=org["tenant"],
            read_ward_ids=[ward_a],
            read_department_ids=[org["dept_icu"]],
            read_campus_ids=[org["campus_main"], org["campus_east"]],
            actor_role="head_nurse",
            actor_user_id=org["user_head_a"],
        )
        before_gov = resolve_effective_governance(conn, org["tenant"], ward_a)
        assert before_gov["has_configured_row"] is False

    # Configure multi-level governance:
    # tenant: night_interval_hours=48, monthly_night_max=8, daily_work_minutes_max=720,
    #         consecutive_night_max=2, independent_duty_check_enabled=True,
    #         department_load_balance_enabled=True, emergency_tier2_tier3_enabled=False,
    #         ward_overridable_keys=['daily_work_minutes_max', 'consecutive_night_max']
    assert (
        nursing.put(
            f"/rule-governance/scopes/tenant/{org['tenant']}",
            {
                "expected_version": 0,
                "pregnancy_prohibition_enabled": True,
                "independent_duty_check_enabled": True,
                "department_load_balance_enabled": True,
                "emergency_tier2_tier3_enabled": False,
                "night_interval_hours": 48,
                "monthly_night_max": 8,
                "daily_work_minutes_max": 720,
                "consecutive_night_max": 2,
                "mentor_capacity": 2,
                "ward_overridable_keys": ["daily_work_minutes_max", "consecutive_night_max"],
            },
        ).status_code
        == 200
    )
    # campus_east overrides monthly_night_max=6
    assert (
        nursing.put(
            f"/rule-governance/scopes/campus/{org['campus_east']}",
            {"expected_version": 0, "monthly_night_max": 6},
        ).status_code
        == 200
    )
    # department overrides night_interval_hours=36
    assert (
        nursing.put(
            f"/rule-governance/scopes/department/{org['dept_icu']}",
            {"expected_version": 0, "night_interval_hours": 36},
        ).status_code
        == 200
    )
    # ward_a overrides daily_work_minutes_max=600 (allowed by whitelist)
    assert (
        head_a.put(
            f"/rule-governance/scopes/ward/{ward_a}",
            {"expected_version": 0, "daily_work_minutes_max": 600},
        ).status_code
        == 200
    )

    period = _create_period(head_a, ward_a, "2026-11-02", "2026-11-08")
    pid = period["id"]

    # Check snapshot via solve-job creation
    job_resp = head_a.post(f"/wards/{ward_a}/periods/{pid}/solve-jobs", {})
    assert job_resp.status_code == 202, job_resp.text
    job_id = job_resp.json()["id"]
    inp = head_a.get(f"/wards/{ward_a}/solve-jobs/{job_id}/input").json()["problem"]

    rules_by_id = {r["id"]: r for r in inp["rules"]}
    assert rules_by_id["gov-night-interval"]["params"]["min_interval_hours"] == 36
    assert rules_by_id["gov-monthly-night-max"]["params"]["max"] == 6
    assert (
        rules_by_id["gov-monthly-night-max"]["params"]["include_external_published_nights"] is True
    )
    assert rules_by_id["gov-daily-work-max"]["params"]["max"] == 600
    assert rules_by_id["gov-daily-work-max"]["params"]["window"] == "day"
    assert rules_by_id["gov-consecutive-night-max"]["params"]["max_run"] == 2
    assert "gov-independent-duty" in rules_by_id
    assert inp.get("emergency_allow_tier2_tier3", False) is False

    # Validate snapshot directly has governance_effective metadata
    # including department_load_balance_enabled
    with connect_dicts(app_dsn) as conn, conn.transaction():
        _set_gucs(
            conn,
            tenant_id=org["tenant"],
            read_ward_ids=[ward_a],
            read_department_ids=[org["dept_icu"]],
            read_campus_ids=[org["campus_main"], org["campus_east"]],
            actor_role="head_nurse",
            actor_user_id=org["user_head_a"],
        )
        p_row = conn.execute("SELECT * FROM schedule_period WHERE id = %s", (pid,)).fetchone()
        assert p_row is not None
        snap = build_snapshot(conn, ward_a, p_row)
        assert snap.governance_effective["department_load_balance_enabled"] is True

    # Validate: S001 working L13 (780 min > 600) triggers gov-daily-work-max;
    # S002 working N triggers gov-independent-duty.
    val_resp = head_a.post(
        f"/wards/{ward_a}/periods/{pid}/rosters/validate",
        {
            "base_version": 0,
            "cells": {
                "S001": ["L13", "休", "休", "休", "休", "休", "休"],
                "S002": ["N", "休", "休", "休", "休", "休", "休"],
            },
        },
    )
    assert val_resp.status_code == 200, val_resp.text
    vids = {v["rule_id"] for v in val_resp.json()["violations"]}
    assert "gov-daily-work-max" in vids
    assert "gov-independent-duty" in vids

    # Validate emergency_tier2_tier3_enabled: OFF -> T2+T3 same day is blocked
    em_off = head_a.post(
        f"/wards/{ward_a}/periods/{pid}/rosters/validate",
        {
            "base_version": 0,
            "assignments": [
                {"staff": "S001", "date": "2026-11-02", "slot": "oncall_tier2", "shift_code": "T2"},
                {"staff": "S001", "date": "2026-11-02", "slot": "oncall_tier3", "shift_code": "T3"},
                {"staff": "S002", "date": "2026-11-02", "slot": "primary", "shift_code": "休"},
            ]
            + [
                {
                    "staff": s,
                    "date": f"2026-11-0{d}",
                    "slot": "primary",
                    "shift_code": "休",
                }
                for s in ("S001", "S002")
                for d in range(3, 9)
            ],
        },
    )
    assert em_off.status_code == 200, em_off.text
    assert any(v["rule_id"] == "route_a.emergency_required" for v in em_off.json()["violations"])

    # Turn emergency_tier2_tier3_enabled ON at tenant level -> T2+T3 passes!
    assert (
        nursing.put(
            f"/rule-governance/scopes/tenant/{org['tenant']}",
            {"expected_version": 1, "emergency_tier2_tier3_enabled": True},
        ).status_code
        == 200
    )
    em_on = head_a.post(
        f"/wards/{ward_a}/periods/{pid}/rosters/validate",
        {
            "base_version": 0,
            "assignments": [
                {"staff": "S001", "date": "2026-11-02", "slot": "oncall_tier2", "shift_code": "T2"},
                {"staff": "S001", "date": "2026-11-02", "slot": "oncall_tier3", "shift_code": "T3"},
                {"staff": "S002", "date": "2026-11-02", "slot": "primary", "shift_code": "休"},
            ]
            + [
                {
                    "staff": s,
                    "date": f"2026-11-0{d}",
                    "slot": "primary",
                    "shift_code": "休",
                }
                for s in ("S001", "S002")
                for d in range(3, 9)
            ],
        },
    )
    assert em_on.status_code == 200, em_on.text
    assert not any(v["rule_id"] == "route_a.emergency_required" for v in em_on.json()["violations"])


def test_zero_qualified_mentors_hard_blocks_intern_and_no_synthetic_labels(
    owner: psycopg.Connection, client: TestClient
) -> None:
    """When a ward has an intern and 0 mentor_qualified staff, gov-mentor-capacity
    (allow_empty=True, staff_b.ids=[]) hard-blocks the intern on any work shift,
    and intern has counts_for_coverage=False with no synthetic labels injected.
    """
    org = _setup_multi_campus_org(owner, client)
    ward_a: uuid.UUID = org["ward_a"]
    head_a: Api = org["head_a"]

    # Regular nurse WITHOUT mentor_qualified
    assert (
        head_a.post(
            f"/wards/{ward_a}/staff",
            {
                "code": "S001",
                "employee_no": "E2001",
                "name": "合成普通护士",
                "labels": ["N1"],
                "pools": ["rotating"],
                "mentor_qualified": False,
            },
        ).status_code
        == 201
    )
    # Intern
    assert (
        head_a.post(
            f"/wards/{ward_a}/staff",
            {
                "code": "S_INT1",
                "employee_no": "E2002",
                "name": "合成实习生甲",
                "labels": ["intern"],
                "pools": ["rotating"],
                "mentor_qualified": False,
            },
        ).status_code
        == 201
    )

    period = _create_period(head_a, ward_a, "2026-11-02", "2026-11-08")
    pid = period["id"]

    # Inspect solve-job input: counts_for_coverage=False, no synthetic labels, allow_empty=True
    job_resp = head_a.post(f"/wards/{ward_a}/periods/{pid}/solve-jobs", {})
    assert job_resp.status_code == 202, job_resp.text
    inp = head_a.get(f"/wards/{ward_a}/solve-jobs/{job_resp.json()['id']}/input").json()["problem"]

    staff_by_id = {s["id"]: s for s in inp["staff"]}
    assert staff_by_id["S_INT1"]["counts_for_coverage"] is False
    assert staff_by_id["S_INT1"]["labels"] == ["intern"]
    assert "counts_for_coverage" not in staff_by_id["S001"]
    assert staff_by_id["S001"]["labels"] == ["N1"]

    mentor_rule = next(r for r in inp["rules"] if r["id"] == "gov-mentor-capacity")
    assert mentor_rule["allow_empty"] is True
    assert mentor_rule["params"]["staff_a"] == {"ids": ["S_INT1"]}
    assert mentor_rule["params"]["staff_b"] == {"ids": []}
    assert mentor_rule["params"]["max_mentees_per_mentor"] == 2

    # Validate: intern assigned to A with 0 qualified mentors -> hard violation
    val = head_a.post(
        f"/wards/{ward_a}/periods/{pid}/rosters/validate",
        {
            "base_version": 0,
            "cells": {
                "S001": ["A", "休", "休", "休", "休", "休", "休"],
                "S_INT1": ["A", "休", "休", "休", "休", "休", "休"],
            },
        },
    )
    assert val.status_code == 200, val.text
    assert val.json()["hard_violations"] >= 1
    assert any(v["rule_id"] == "gov-mentor-capacity" for v in val.json()["violations"])

    # Saving this roster must mark publishable=False
    saved = head_a.post(
        f"/wards/{ward_a}/periods/{pid}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "S001": ["A", "休", "休", "休", "休", "休", "休"],
                "S_INT1": ["A", "休", "休", "休", "休", "休", "休"],
            },
        },
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["publishable"] is False


def test_specialist_cannot_bypass_pregnancy_and_snapshot_redacts_sensitive_terms(
    owner: psycopg.Connection, client: TestClient, app_dsn: str
) -> None:
    """scheduler_specialist (blocked by RLS from reading staff_pregnancy_lactation)
    still gets hard-blocked when validating/saving/solving a pregnant nurse on night,
    high_risk, oncall_tier2, or night-tagged oncall_tier3 inside the window, without
    blocking outside the window, and zero sensitive words leak into snapshot or response.
    """
    org = _setup_multi_campus_org(owner, client)
    ward_a: uuid.UUID = org["ward_a"]
    head_a: Api = org["head_a"]
    spec: Api = org["spec"]

    s1 = head_a.post(
        f"/wards/{ward_a}/staff",
        {
            "code": "S001",
            "employee_no": "E3001",
            "name": "合成孕哺护士",
            "labels": ["N3"],
            "pools": ["rotating"],
        },
    ).json()
    staff_id = s1["id"]

    # Head nurse records pregnancy window [2026-11-03, 2026-11-05]
    preg_resp = head_a.post(
        f"/wards/{ward_a}/staff/{staff_id}/pregnancy-lactation",
        {
            "status_type": "pregnancy",
            "start_date": "2026-11-03",
            "end_date": "2026-11-05",
        },
    )
    assert preg_resp.status_code == 201, preg_resp.text

    # Confirm specialist cannot directly read pregnancy-lactation endpoint (RLS/RBAC)
    assert spec.get(f"/wards/{ward_a}/staff/{staff_id}/pregnancy-lactation").status_code == 403

    period = _create_period(spec, ward_a, "2026-11-02", "2026-11-08")
    pid = period["id"]

    # Specialist creates solve-job and inspects solve_input: must contain anonymized rule, no leaks
    job_resp = spec.post(f"/wards/{ward_a}/periods/{pid}/solve-jobs", {})
    assert job_resp.status_code == 202, job_resp.text
    inp = spec.get(f"/wards/{ward_a}/solve-jobs/{job_resp.json()['id']}/input").json()["problem"]
    inp_text = json.dumps(inp, ensure_ascii=False).lower()
    for forbidden in ("pregnancy", "lactation", "孕期", "哺乳期", "妊娠", "怀孕"):
        assert forbidden not in inp_text

    restrict_rules = [r for r in inp["rules"] if r["id"].startswith("gov-restrict-")]
    assert len(restrict_rules) == 1
    assert restrict_rules[0]["business_label"] == "受限班次禁排"
    denied_codes = set(restrict_rules[0]["params"]["shifts"]["codes"])
    assert {"N", "HR", "T2", "T3N"} <= denied_codes
    assert "T3" not in denied_codes  # pure non-night tier3 not banned

    # Specialist validates: inside window (11-03 N, 11-04 T2, 11-05 T3N) -> hard blocked!
    val_in = spec.post(
        f"/wards/{ward_a}/periods/{pid}/rosters/validate",
        {
            "base_version": 0,
            "assignments": [
                {"staff": "S001", "date": "2026-11-02", "slot": "primary", "shift_code": "休"},
                {"staff": "S001", "date": "2026-11-03", "slot": "primary", "shift_code": "N"},
                {"staff": "S001", "date": "2026-11-04", "slot": "primary", "shift_code": "A"},
                {"staff": "S001", "date": "2026-11-04", "slot": "oncall_tier2", "shift_code": "T2"},
                {
                    "staff": "S001",
                    "date": "2026-11-05",
                    "slot": "oncall_tier3",
                    "shift_code": "T3N",
                },
                {"staff": "S001", "date": "2026-11-06", "slot": "primary", "shift_code": "休"},
                {"staff": "S001", "date": "2026-11-07", "slot": "primary", "shift_code": "休"},
                {"staff": "S001", "date": "2026-11-08", "slot": "primary", "shift_code": "休"},
            ],
        },
    )
    assert val_in.status_code == 200, val_in.text
    val_body = val_in.json()
    assert val_body["hard_violations"] >= 3
    val_text = json.dumps(val_body, ensure_ascii=False).lower()
    for forbidden in ("pregnancy", "lactation", "孕期", "哺乳期", "妊娠", "怀孕"):
        assert forbidden not in val_text

    # Specialist saves violating draft -> publishable=False
    saved = spec.post(
        f"/wards/{ward_a}/periods/{pid}/rosters",
        {
            "expected_version": 0,
            "cells": {"S001": ["休", "N", "休", "休", "休", "休", "休"]},
        },
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["publishable"] is False

    # Outside window (11-02 N and 11-06 N) -> 0 violations!
    val_out = spec.post(
        f"/wards/{ward_a}/periods/{pid}/rosters/validate",
        {
            "base_version": 0,
            "cells": {"S001": ["N", "休", "休", "休", "N", "休", "休"]},
        },
    )
    assert val_out.status_code == 200, val_out.text
    assert val_out.json()["hard_violations"] == 0

    # Defense-in-depth: nurse role with ward_a in read_ward_ids must get [] from helper
    with connect_dicts(app_dsn) as conn, conn.transaction():
        _set_gucs(
            conn,
            tenant_id=org["tenant"],
            read_ward_ids=[ward_a],
            write_ward_ids=[],
            actor_role="nurse",
        )
        nurse_restr = conn.execute(
            "SELECT * FROM effective_ward_restriction_windows(%s, %s, %s)",
            (ward_a, date(2026, 11, 2), date(2026, 11, 8)),
        ).fetchall()
        assert nurse_restr == []


def test_cross_ward_night_aggregation_48h_cross_month_and_replacement_dedup(
    owner: psycopg.Connection, client: TestClient, app_dsn: str
) -> None:
    """Single-ward head_nurse of ward_a (no RLS read on ward_b):
    1. Aggregates same employee's published nights in ward_b with a DIFFERENT shift code (BN);
    2. Enforces 48h night interval across month boundary (10-31 night in ward_b -> 11-03 07:59);
    3. Deduplicates current-period published nights via replaced_assignment_ids on edit/re-validate;
    4. Legacy cells fallback produces assignment_id <= 64 matching Ident regex;
    5. Both SECURITY DEFINER functions fail closed for unauthorized wards.
    """
    org = _setup_multi_campus_org(owner, client)
    ward_a: uuid.UUID = org["ward_a"]
    ward_b: uuid.UUID = org["ward_b"]
    head_a: Api = org["head_a"]
    head_b: Api = org["head_b"]
    nursing: Api = org["nursing"]

    # Configure governance on tenant: monthly_night_max=3, night_interval_hours=48
    assert (
        nursing.put(
            f"/rule-governance/scopes/tenant/{org['tenant']}",
            {
                "expected_version": 0,
                "night_interval_hours": 48,
                "monthly_night_max": 3,
                "daily_work_minutes_max": 720,
                "consecutive_night_max": 3,
            },
        ).status_code
        == 200
    )

    # Seed ward_b with DIFFERENT night shift code 'BN' (is_night=True, 22:00-08:00)
    for shift in (
        SHIFT_DAY,
        {
            "code": "BN",
            "display_name": "二区大夜",
            "color": "#722ed1",
            "state": "work",
            "segments": [{"start": "22:00", "end": "08:00"}],
            "paid_minutes": 600,
            "tags": ["ward_b_night"],
            "is_night": True,
        },
        SHIFT_REST,
    ):
        assert head_b.post(f"/wards/{ward_b}/shift-types", shift).status_code == 201
    assert (
        head_b.put(f"/wards/{ward_b}/rule-set", {"expected_version": 0, "rules": []}).status_code
        == 201
    )

    # Same nurse transferred from ward_b (B001) to ward_a (S001) with verified lineage
    resp_b = head_b.post(
        f"/wards/{ward_b}/staff",
        {
            "code": "B001",
            "employee_no": "E8888",
            "name": "合成跨区护士",
            "labels": ["N3"],
            "pools": ["rotating"],
        },
    )
    assert resp_b.status_code == 201, resp_b.text
    resp_a = head_a.post(
        f"/wards/{ward_a}/staff",
        {
            "code": "S001",
            "employee_no": "E8888",
            "name": "合成跨区护士",
            "labels": ["N3"],
            "pools": ["rotating"],
        },
    )
    assert resp_a.status_code == 201, resp_a.text
    owner.execute(
        "UPDATE staff SET previous_staff_id = %s WHERE id = %s",
        (uuid.UUID(resp_b.json()["id"]), uuid.UUID(resp_a.json()["id"])),
    )

    # Publish 2 nights in ward_b in October (2026-10-25 and 2026-10-31)
    pb = _create_period(head_b, ward_b, "2026-10-25", "2026-10-31")
    r_save_b = head_b.post(
        f"/wards/{ward_b}/periods/{pb['id']}/rosters",
        {
            "expected_version": 0,
            "cells": {"B001": ["BN", "休", "休", "休", "休", "休", "BN"]},
        },
    )
    assert r_save_b.status_code == 201, r_save_b.text
    assert r_save_b.json()["publishable"] is True
    r_pub_b = head_b.post(
        f"/wards/{ward_b}/periods/{pb['id']}/publish",
        {"expected_version": r_save_b.json()["version"]},
    )
    assert r_pub_b.status_code == 200, r_pub_b.text

    # 1. Cross-ward monthly night cap in October (monthly_night_max=3, ward_b already has 2):
    #    ward_a period 2026-10-18..2026-10-24: 1 night -> total 3 passes; 2 nights -> total 4 fails.
    pa_oct = _create_period(head_a, ward_a, "2026-10-18", "2026-10-24")
    val_ok = head_a.post(
        f"/wards/{ward_a}/periods/{pa_oct['id']}/rosters/validate",
        {
            "base_version": 0,
            "cells": {"S001": ["N", "休", "休", "休", "休", "休", "休"]},
        },
    )
    assert val_ok.status_code == 200, val_ok.text
    assert val_ok.json()["hard_violations"] == 0

    val_over = head_a.post(
        f"/wards/{ward_a}/periods/{pa_oct['id']}/rosters/validate",
        {
            "base_version": 0,
            "cells": {"S001": ["N", "休", "休", "N", "休", "休", "休"]},
        },
    )
    assert val_over.status_code == 200, val_over.text
    assert any(v["rule_id"] == "gov-monthly-night-max" for v in val_over.json()["violations"])

    # 2. Current-period published replacement dedup:
    #    Save & publish pa_oct with 1 night (total Oct nights = 2 + 1 = 3 == max).
    #    Re-validating pa_oct with 1 night must NOT double-count pa_oct's published night!
    save_oct = head_a.post(
        f"/wards/{ward_a}/periods/{pa_oct['id']}/rosters",
        {
            "expected_version": 0,
            "cells": {"S001": ["N", "休", "休", "休", "休", "休", "休"]},
        },
    )
    assert save_oct.status_code == 201, save_oct.text
    pub_oct = head_a.post(
        f"/wards/{ward_a}/periods/{pa_oct['id']}/publish",
        {"expected_version": save_oct.json()["version"]},
    )
    assert pub_oct.status_code == 200, pub_oct.text

    # Re-validate same period with 1 night (shifted to 10-19) -> still total 3 <= 3 (0 violations)
    reval_ok = head_a.post(
        f"/wards/{ward_a}/periods/{pa_oct['id']}/rosters/validate",
        {
            "base_version": save_oct.json()["version"],
            "cells": {"S001": ["休", "N", "休", "休", "休", "休", "休"]},
        },
    )
    assert reval_ok.status_code == 200, reval_ok.text
    assert reval_ok.json()["hard_violations"] == 0

    # Verify snapshot puts pa_oct's published assignment_id in replaced_assignment_ids
    with connect_dicts(app_dsn) as conn, conn.transaction():
        _set_gucs(
            conn,
            tenant_id=org["tenant"],
            read_ward_ids=[ward_a],
            read_department_ids=[org["dept_icu"]],
            read_campus_ids=[org["campus_main"], org["campus_east"]],
            actor_role="head_nurse",
            actor_user_id=org["user_head_a"],
        )
        p_oct_row = conn.execute(
            "SELECT * FROM schedule_period WHERE id = %s", (pa_oct["id"],)
        ).fetchone()
        assert p_oct_row is not None
        snap_oct = build_snapshot(conn, ward_a, p_oct_row)
        ext = snap_oct.problem["history"]["external_published_nights"]
        rep = set(snap_oct.problem["history"]["replaced_assignment_ids"])
        assert len(ext) == 3  # 2 from ward_b + 1 from pa_oct
        assert len(rep) == 1  # the 1 from pa_oct

    # 3. Cross-month 48h interval:
    #    ward_b published BN on 2026-10-31 (22:00 -> 11-01 08:00).
    #    In ward_a Nov period 2026-11-01..2026-11-07:
    #    11-03 NE (07:59 -> 47h59m) fails gov-night-interval; 11-03 NX (08:00 -> 48h00m) passes!
    pa_nov = _create_period(head_a, ward_a, "2026-11-01", "2026-11-07")
    val_4759 = head_a.post(
        f"/wards/{ward_a}/periods/{pa_nov['id']}/rosters/validate",
        {
            "base_version": 0,
            "cells": {"S001": ["休", "休", "NE", "休", "休", "休", "休"]},
        },
    )
    assert val_4759.status_code == 200, val_4759.text
    assert any(v["rule_id"] == "gov-night-interval" for v in val_4759.json()["violations"])

    val_4800 = head_a.post(
        f"/wards/{ward_a}/periods/{pa_nov['id']}/rosters/validate",
        {
            "base_version": 0,
            "cells": {"S001": ["休", "休", "NX", "休", "休", "休", "休"]},
        },
    )
    assert val_4800.status_code == 200, val_4800.text
    assert val_4800.json()["hard_violations"] == 0

    # 4. Legacy cells fallback (rv.assignments IS NULL) produces Ident-valid assignment_id <= 64
    owner.execute(
        "UPDATE roster_version SET assignments = NULL WHERE period_id = %s",
        (pb["id"],),
    )
    with connect_dicts(app_dsn) as conn, conn.transaction():
        _set_gucs(
            conn,
            tenant_id=org["tenant"],
            read_ward_ids=[ward_a],
            actor_role="head_nurse",
            actor_user_id=org["user_head_a"],
        )
        rows = conn.execute(
            "SELECT * FROM published_external_night_assignments(%s, %s, %s)",
            (ward_a, date(2026, 10, 1), date(2026, 10, 31)),
        ).fetchall()
        legacy_ids = [
            r["assignment_id"] for r in rows if str(r["source_period_id"]) == str(pb["id"])
        ]
        assert len(legacy_ids) == 2
        for aid in legacy_ids:
            assert len(aid) <= 64
            assert IDENT_RE.match(aid), aid

        # 5. Fail-closed check: head_a querying ward_b directly returns empty set
        unauth_nights = conn.execute(
            "SELECT * FROM published_external_night_assignments(%s, %s, %s)",
            (ward_b, date(2026, 10, 1), date(2026, 10, 31)),
        ).fetchall()
        assert unauth_nights == []
        unauth_restr = conn.execute(
            "SELECT * FROM effective_ward_restriction_windows(%s, %s, %s)",
            (ward_b, date(2026, 10, 1), date(2026, 10, 31)),
        ).fetchall()
        assert unauth_restr == []

        # 6. Defense-in-depth: nurse role with own ward_a in read_ward_ids must get []
        _set_gucs(
            conn,
            tenant_id=org["tenant"],
            read_ward_ids=[ward_a],
            write_ward_ids=[],
            actor_role="nurse",
        )
        nurse_nights = conn.execute(
            "SELECT * FROM published_external_night_assignments(%s, %s, %s)",
            (ward_a, date(2026, 10, 1), date(2026, 10, 31)),
        ).fetchall()
        assert nurse_nights == []
        nurse_restr = conn.execute(
            "SELECT * FROM effective_ward_restriction_windows(%s, %s, %s)",
            (ward_a, date(2026, 10, 1), date(2026, 10, 31)),
        ).fetchall()
        assert nurse_restr == []


def test_migration_0015_upgrade_and_lossless_downgrade_to_0014(
    isolated_0015_db: tuple[str, str, str],
) -> None:
    """0015 creates the 2 read-only SECURITY DEFINER helpers and downgrades cleanly to 0014."""
    url, owner_dsn, _app_dsn = isolated_0015_db
    fn_names = (
        "effective_ward_restriction_windows",
        "published_external_night_assignments",
    )

    with psycopg.connect(owner_dsn) as conn:
        ver = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        assert ver == ("0015",)
        found = {
            r[0]
            for r in conn.execute(
                "SELECT proname FROM pg_proc WHERE proname = ANY(%s)", (list(fn_names),)
            ).fetchall()
        }
        assert found == set(fn_names)

    # Lossless downgrade 0015 -> 0014
    command.downgrade(migrate.config(url), "0014")
    with psycopg.connect(owner_dsn) as conn:
        ver = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        assert ver == ("0014",)
        found = {
            r[0]
            for r in conn.execute(
                "SELECT proname FROM pg_proc WHERE proname = ANY(%s)", (list(fn_names),)
            ).fetchall()
        }
        assert found == set()

    # Re-upgrade 0014 -> 0015
    migrate.upgrade(url, "0015")
    with psycopg.connect(owner_dsn) as conn:
        ver = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        assert ver == ("0015",)
        found = {
            r[0]
            for r in conn.execute(
                "SELECT proname FROM pg_proc WHERE proname = ANY(%s)", (list(fn_names),)
            ).fetchall()
        }
        assert found == set(fn_names)
