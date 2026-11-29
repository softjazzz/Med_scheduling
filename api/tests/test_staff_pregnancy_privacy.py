"""S27 (1A) T3.1: staff single edit, pregnancy/lactation lifecycle, and nurse privacy hardening.

Covers AC-06, AC-07, AC-08, and AC-09 with all-synthetic data on an isolated temporary PG.
"""

from __future__ import annotations

import io
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
import pytest
from conftest import Api, assert_problem
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from test_ai import app as app  # noqa: F401
from test_ai import dsh_id, ok, tool

from nsched_api import admin
from nsched_api.domain.config import engine_staff

WARD_TZ = ZoneInfo("Asia/Shanghai")

SHIFT_A = {
    "code": "A",
    "display_name": "白班",
    "color": "#1677ff",
    "state": "work",
    "segments": [{"start": "08:00", "end": "16:00"}],
    "paid_minutes": 480,
    "tags": ["day"],
}
# Intentionally set paid_minutes=420 while segment length is 600 (22:00-08:00)
# so tests prove nurse views expose scheduled_minutes (600) and never paid_minutes (420).
SHIFT_N = {
    "code": "N",
    "display_name": "夜班",
    "color": "#722ed1",
    "state": "work",
    "segments": [{"start": "22:00", "end": "08:00"}],
    "paid_minutes": 420,
    "tags": ["night"],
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
}


@dataclass(frozen=True)
class PrivacyWorld:
    tenant_a: uuid.UUID
    tenant_b: uuid.UUID
    campus_a: uuid.UUID
    campus_x: uuid.UUID
    dept_icu: uuid.UUID
    dept_surg: uuid.UUID
    dept_x: uuid.UUID
    ward_a1: uuid.UUID
    ward_a2: uuid.UUID
    ward_b1: uuid.UUID
    ward_x1: uuid.UUID
    staff_s1: uuid.UUID
    staff_s2: uuid.UUID
    user_nursing_a: uuid.UUID
    user_dept_icu: uuid.UUID
    user_dept_surg: uuid.UUID
    user_head_a1: uuid.UUID
    user_head_a2: uuid.UUID
    user_spec_icu: uuid.UUID
    user_nurse_s1: uuid.UUID
    user_nurse_s2: uuid.UUID
    user_nursing_b: uuid.UUID
    user_head_x1: uuid.UUID
    nursing_a: Api
    dept_icu_api: Api
    dept_surg_api: Api
    head_a1: Api
    head_a2: Api
    spec_icu: Api
    nurse_self: Api
    nurse_peer: Api
    nursing_b: Api
    head_x1: Api


def _xlsx_bytes(rows: list[list[Any]], header: list[str]) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(header)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _upload(
    api: Api, path: str, content: bytes, data: dict[str, Any] | None = None, key: str | None = None
):
    return api.client.post(
        "/api/v1" + path,
        files={"file": ("合成人员.xlsx", content, "application/octet-stream")},
        data=data or {},
        headers=api.headers(key),
    )


@pytest.fixture
def privacy_world(owner: psycopg.Connection, client: TestClient) -> PrivacyWorld:
    tenant_a = admin.create_tenant(owner, "合成隐私医院甲")
    tenant_b = admin.create_tenant(owner, "合成隐私医院乙")

    campus_a = admin.create_site(owner, tenant_a, "CAMPUS_A", "本部院区")
    campus_x = admin.create_site(owner, tenant_b, "CAMPUS_X", "乙院本部")

    dept_icu = admin.create_department(owner, tenant_a, "DEPT_ICU", "重症大科", campus_a)
    dept_surg = admin.create_department(owner, tenant_a, "DEPT_SURG", "外科大科", campus_a)
    dept_x = admin.create_department(owner, tenant_b, "DEPT_X", "乙院大科", campus_x)

    ward_a1 = admin.create_ward(
        owner, tenant_a, "WARD_ICU1", "重症一区", [campus_a], department_id=dept_icu
    )
    ward_a2 = admin.create_ward(
        owner, tenant_a, "WARD_ICU2", "重症二区", [campus_a], department_id=dept_icu
    )
    ward_b1 = admin.create_ward(
        owner, tenant_a, "WARD_SURG1", "外科一区", [campus_a], department_id=dept_surg
    )
    ward_x1 = admin.create_ward(
        owner, tenant_b, "WARD_X1", "乙院一区", [campus_x], department_id=dept_x
    )

    user_nursing_a = admin.create_user(owner, tenant_a, "合成护理部甲", "nursing_dept")
    user_dept_icu = admin.create_user(owner, tenant_a, "合成重症科护长", "dept_head_nurse")
    admin.grant_org_scope(
        owner, tenant_a, user_dept_icu, "department", dept_icu, "read", granted_by=user_nursing_a
    )
    user_dept_surg = admin.create_user(owner, tenant_a, "合成外科科护长", "dept_head_nurse")
    admin.grant_org_scope(
        owner, tenant_a, user_dept_surg, "department", dept_surg, "read", granted_by=user_nursing_a
    )

    user_head_a1 = admin.create_user(owner, tenant_a, "合成一区护长", "head_nurse", [ward_a1])
    user_head_a2 = admin.create_user(owner, tenant_a, "合成二区护长", "head_nurse", [ward_a2])
    user_spec_icu = admin.create_user(
        owner, tenant_a, "合成重症排班专员", "scheduler_specialist", employee_no="E9001"
    )
    admin.grant_org_scope(
        owner, tenant_a, user_spec_icu, "department", dept_icu, "write", granted_by=user_nursing_a
    )

    user_nursing_b = admin.create_user(owner, tenant_b, "合成护理部乙", "nursing_dept")
    user_head_x1 = admin.create_user(owner, tenant_b, "合成乙院护长", "head_nurse", [ward_x1])

    head_a1 = Api(client, admin.issue_token(owner, user_head_a1))
    head_a2 = Api(client, admin.issue_token(owner, user_head_a2))
    head_x1 = Api(client, admin.issue_token(owner, user_head_x1))

    base = f"/wards/{ward_a1}"
    for shift in (SHIFT_A, SHIFT_N, SHIFT_REST):
        assert head_a1.post(base + "/shift-types", shift).status_code == 201

    s1 = head_a1.post(
        base + "/staff",
        {
            "code": "S001",
            "employee_no": "E0001",
            "name": "合成护士甲",
            "labels": ["N3", "ICU"],
            "pools": ["rotating"],
            "target_minutes": 9600,
            "long_absences": [{"start": "2027-01-01", "end": "2027-01-10", "category": "leave"}],
        },
    ).json()
    s2 = head_a1.post(
        base + "/staff",
        {
            "code": "S002",
            "employee_no": "E0002",
            "name": "合成护士乙",
            "labels": ["N1"],
            "pools": ["rotating"],
            "target_minutes": 9600,
        },
    ).json()
    assert head_a1.put(base + "/rule-set", {"expected_version": 0, "rules": []}).status_code == 201

    staff_s1 = uuid.UUID(s1["id"])
    staff_s2 = uuid.UUID(s2["id"])

    user_nurse_s1 = admin.create_user(
        owner,
        tenant_a,
        "合成护士甲账号",
        "nurse",
        [ward_a1],
        staff_id=staff_s1,
        employee_no="E0001",
        job_title="主管护师",
    )
    user_nurse_s2 = admin.create_user(
        owner,
        tenant_a,
        "合成护士乙账号",
        "nurse",
        [ward_a1],
        staff_id=staff_s2,
        employee_no="E0002",
        job_title="护师",
    )

    return PrivacyWorld(
        tenant_a=tenant_a,
        tenant_b=tenant_b,
        campus_a=campus_a,
        campus_x=campus_x,
        dept_icu=dept_icu,
        dept_surg=dept_surg,
        dept_x=dept_x,
        ward_a1=ward_a1,
        ward_a2=ward_a2,
        ward_b1=ward_b1,
        ward_x1=ward_x1,
        staff_s1=staff_s1,
        staff_s2=staff_s2,
        user_nursing_a=user_nursing_a,
        user_dept_icu=user_dept_icu,
        user_dept_surg=user_dept_surg,
        user_head_a1=user_head_a1,
        user_head_a2=user_head_a2,
        user_spec_icu=user_spec_icu,
        user_nurse_s1=user_nurse_s1,
        user_nurse_s2=user_nurse_s2,
        user_nursing_b=user_nursing_b,
        user_head_x1=user_head_x1,
        nursing_a=Api(client, admin.issue_token(owner, user_nursing_a)),
        dept_icu_api=Api(client, admin.issue_token(owner, user_dept_icu)),
        dept_surg_api=Api(client, admin.issue_token(owner, user_dept_surg)),
        head_a1=head_a1,
        head_a2=head_a2,
        spec_icu=Api(client, admin.issue_token(owner, user_spec_icu)),
        nurse_self=Api(client, admin.issue_token(owner, user_nurse_s1)),
        nurse_peer=Api(client, admin.issue_token(owner, user_nurse_s2)),
        nursing_b=Api(client, admin.issue_token(owner, user_nursing_b)),
        head_x1=head_x1,
    )


def test_staff_single_edit_phone_job_title_mentor_cas_idempotency_and_privacy(
    privacy_world: PrivacyWorld, owner: psycopg.Connection, client: TestClient
) -> None:
    """AC-06: single-staff edit, CAS, idempotency, and audit/engine/AI privacy."""
    base = f"/wards/{privacy_world.ward_a1}"
    staff_path = f"{base}/staff/{privacy_world.staff_s1}"

    # Initial defaults on existing staff
    initial = privacy_world.head_a1.get(staff_path)
    assert initial.status_code == 200, initial.text
    init_body = initial.json()
    assert init_body["phone"] is None
    assert init_body["job_title"] is None
    assert init_body["mentor_qualified"] is False

    # Create a new staff with optional fields populated
    created = privacy_world.head_a1.post(
        base + "/staff",
        {
            "employee_no": "E0003",
            "name": "合成带教老师",
            "labels": ["N3"],
            "phone": " 13800003333 ",
            "job_title": "副主任护师",
            "mentor_qualified": True,
        },
    )
    assert created.status_code == 201, created.text
    c_body = created.json()
    assert c_body["phone"] == "13800003333"
    assert c_body["job_title"] == "副主任护师"
    assert c_body["mentor_qualified"] is True

    # PATCH update with phone, job_title, mentor_qualified + idempotency replay
    patch_payload = {
        "expected_version": 1,
        "phone": " 13800001234 ",
        "job_title": "主管护师",
        "mentor_qualified": True,
    }
    patched = privacy_world.head_a1.patch(staff_path, patch_payload, key="staff-edit-1")
    assert patched.status_code == 200, patched.text
    p_body = patched.json()
    assert p_body["version"] == 2
    assert p_body["phone"] == "13800001234"
    assert p_body["job_title"] == "主管护师"
    assert p_body["mentor_qualified"] is True

    replay = privacy_world.head_a1.patch(staff_path, patch_payload, key="staff-edit-1")
    assert replay.status_code == 200
    assert replay.headers.get("Idempotent-Replayed") == "true"
    assert replay.json() == p_body

    # Stale expected_version -> 409 VERSION_CONFLICT
    stale = privacy_world.head_a1.patch(staff_path, {"expected_version": 1, "job_title": "护师"})
    stale_body = assert_problem(stale, 409, "VERSION_CONFLICT")
    assert stale_body["current_version"] == 2

    # Invalid phone numbers -> 422 VALIDATION_FAILED
    for bad_phone in ("12345", "23800001234", "1380000123a", "138000012345"):
        bad_resp = privacy_world.head_a1.patch(
            staff_path, {"expected_version": 2, "phone": bad_phone}
        )
        bad_body = assert_problem(bad_resp, 422, "VALIDATION_FAILED")
        assert any(e["path"] == "phone" for e in bad_body["errors"]), bad_body

    # mentor_qualified cannot be null -> 422 VALIDATION_FAILED
    null_mentor = privacy_world.head_a1.patch(
        staff_path, {"expected_version": 2, "mentor_qualified": None}
    )
    assert_problem(null_mentor, 422, "VALIDATION_FAILED")

    # Clear phone and job_title with null, flip mentor_qualified back to False
    cleared = privacy_world.head_a1.patch(
        staff_path,
        {"expected_version": 2, "phone": None, "job_title": None, "mentor_qualified": False},
    )
    assert cleared.status_code == 200, cleared.text
    cl_body = cleared.json()
    assert cl_body["version"] == 3
    assert cl_body["phone"] is None
    assert cl_body["job_title"] is None
    assert cl_body["mentor_qualified"] is False

    # Set phone again for engine_staff & AI staff_lookup leak checks
    set_again = privacy_world.head_a1.patch(
        staff_path, {"expected_version": 3, "phone": "13900005678", "job_title": "主管护师"}
    )
    assert set_again.status_code == 200

    # audit_event.detail must record field names only, NEVER phone plaintext
    audit_rows = owner.execute(
        "SELECT action, detail FROM audit_event "
        "WHERE ward_id = %s AND action IN ('staff.create', 'staff.update')",
        (privacy_world.ward_a1,),
    ).fetchall()
    audit_blob = json.dumps(audit_rows, ensure_ascii=False, default=str)
    assert "13800001234" not in audit_blob
    assert "13800003333" not in audit_blob
    assert "13900005678" not in audit_blob
    update_details = [r[1] for r in audit_rows if r[0] == "staff.update"]
    assert any("phone" in (d or {}).get("fields", []) for d in update_details)

    # Register pregnancy too so engine_staff & AI staff_lookup exclude both phone & pregnancy
    today = datetime.now(WARD_TZ).date()
    preg = privacy_world.head_a1.post(
        f"{staff_path}/pregnancy-lactation",
        {
            "status_type": "pregnancy",
            "start_date": (today - timedelta(days=5)).isoformat(),
            "end_date": (today + timedelta(days=30)).isoformat(),
        },
    )
    assert preg.status_code == 201, preg.text

    # Check engine_staff helper directly + solve_input snapshot
    row_dict = owner.execute(
        "SELECT id, code, employee_no, name, labels, pools, sites, employment_start, "
        "employment_end, target_minutes, long_absences, phone, job_title, mentor_qualified, "
        "version, archived_at FROM staff WHERE id = %s",
        (privacy_world.staff_s1,),
    ).fetchone()
    assert row_dict is not None
    cols = [
        "id",
        "code",
        "employee_no",
        "name",
        "labels",
        "pools",
        "sites",
        "employment_start",
        "employment_end",
        "target_minutes",
        "long_absences",
        "phone",
        "job_title",
        "mentor_qualified",
        "version",
        "archived_at",
    ]
    eng = engine_staff(dict(zip(cols, row_dict, strict=True)))
    assert "phone" not in eng
    assert "pregnancy_lactation" not in eng
    assert "13900005678" not in json.dumps(eng, ensure_ascii=False)

    period = privacy_world.head_a1.post(
        base + "/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()
    job = privacy_world.head_a1.post(f"{base}/periods/{period['id']}/solve-jobs", {})
    assert job.status_code == 202, job.text
    snap = privacy_world.head_a1.get(f"{base}/solve-jobs/{job.json()['id']}/input")
    assert snap.status_code == 200
    assert "13900005678" not in snap.text
    assert "pregnancy" not in snap.text
    for member in snap.json()["problem"]["staff"]:
        assert "phone" not in member
        assert "pregnancy_lactation" not in member

    # AI staff_lookup must not expose phone or pregnancy
    session_resp = privacy_world.head_a1.post(base + "/ai/sessions", {})
    assert session_resp.status_code == 201, session_resp.text
    sid = dsh_id(owner, session_resp.json()["id"])
    lookup = tool(client, sid, "staff_lookup", {"code": "S001"})
    items = ok(lookup)
    assert len(items) == 1
    assert set(items[0]) == {"code", "labels", "pools", "active"}
    assert "13900005678" not in lookup.text
    assert "pregnancy" not in lookup.text


def test_pregnancy_lactation_lifecycle_expiry_terminate_overlap_and_auth(
    privacy_world: PrivacyWorld,
) -> None:
    """AC-07: register, boundary expiry, manual terminate CAS/repeat, overlap, and 403."""
    today = datetime.now(WARD_TZ).date()
    base = f"/wards/{privacy_world.ward_a1}"
    s1_url = f"{base}/staff/{privacy_world.staff_s1}/pregnancy-lactation"
    s2_url = f"{base}/staff/{privacy_world.staff_s2}/pregnancy-lactation"

    # 1. Invalid date order -> 422
    bad_dates = privacy_world.head_a1.post(
        s1_url,
        {
            "status_type": "pregnancy",
            "start_date": today.isoformat(),
            "end_date": (today - timedelta(days=1)).isoformat(),
        },
    )
    assert_problem(bad_dates, 422, "VALIDATION_FAILED")

    # Extra medical field rejected (extra="forbid") -> 422
    extra_med = privacy_world.head_a1.post(
        s1_url,
        {
            "status_type": "pregnancy",
            "start_date": today.isoformat(),
            "end_date": today.isoformat(),
            "diagnosis": "不应采集诊断",
        },
    )
    assert_problem(extra_med, 422, "VALIDATION_FAILED")

    # 2. end_date == today is still active=True, effective_state="active"
    reg_payload = {
        "status_type": "pregnancy",
        "start_date": (today - timedelta(days=10)).isoformat(),
        "end_date": today.isoformat(),
    }
    created = privacy_world.head_a1.post(s1_url, reg_payload, key="preg-s1-create")
    assert created.status_code == 201, created.text
    rec = created.json()
    assert rec["staff_id"] == str(privacy_world.staff_s1)
    assert rec["status_type"] == "pregnancy"
    assert rec["effective_state"] == "active"
    assert rec["active"] is True
    assert rec["version"] == 1
    assert rec["restrictions"]["forbid_night"] is True
    assert rec["restrictions"]["forbid_oncall_tier2"] is True
    assert rec["restrictions"]["forbid_high_risk"] is True
    assert rec["restrictions"]["enforce_daily_hours_cap"] is True
    assert rec["restrictions"]["prefer_day"] is True

    # Idempotent replay
    replayed = privacy_world.head_a1.post(s1_url, reg_payload, key="preg-s1-create")
    assert replayed.status_code == 201
    assert replayed.headers.get("Idempotent-Replayed") == "true"
    assert replayed.json() == rec

    # 3. Overlapping active record -> 409 PREGNANCY_LACTATION_OVERLAP
    overlap = privacy_world.head_a1.post(
        s1_url,
        {
            "status_type": "lactation",
            "start_date": today.isoformat(),
            "end_date": (today + timedelta(days=60)).isoformat(),
        },
    )
    assert_problem(overlap, 409, "PREGNANCY_LACTATION_OVERLAP")

    # 4. end_date < today automatically evaluates as expired & active=False
    expired_reg = privacy_world.head_a1.post(
        s2_url,
        {
            "status_type": "lactation",
            "start_date": (today - timedelta(days=30)).isoformat(),
            "end_date": (today - timedelta(days=1)).isoformat(),
        },
    )
    assert expired_reg.status_code == 201, expired_reg.text
    exp_body = expired_reg.json()
    assert exp_body["effective_state"] == "expired"
    assert exp_body["active"] is False

    # Future record evaluates as scheduled & active=False
    future_reg = privacy_world.head_a1.post(
        s2_url,
        {
            "status_type": "pregnancy",
            "start_date": (today + timedelta(days=5)).isoformat(),
            "end_date": (today + timedelta(days=90)).isoformat(),
        },
    )
    assert future_reg.status_code == 201, future_reg.text
    assert future_reg.json()["effective_state"] == "scheduled"
    assert future_reg.json()["active"] is False

    # 5. Manual early termination: CAS 409 -> valid 200 -> repeat 409 ALREADY_TERMINATED
    term_url = f"{s1_url}/{rec['id']}/terminate"
    cas_fail = privacy_world.head_a1.post(term_url, {"expected_version": 99, "note": "版本不对"})
    cas_body = assert_problem(cas_fail, 409, "VERSION_CONFLICT")
    assert cas_body["current_version"] == 1

    terminated = privacy_world.head_a1.post(
        term_url, {"expected_version": 1, "note": "人工提前终止"}, key="preg-s1-term"
    )
    assert terminated.status_code == 200, terminated.text
    t_body = terminated.json()
    assert t_body["effective_state"] == "terminated"
    assert t_body["active"] is False
    assert t_body["version"] == 2
    assert t_body["terminated_at"] is not None

    # Repeat terminate with current version (new idempotency key) -> 409 ALREADY_TERMINATED
    repeat = privacy_world.head_a1.post(
        term_url, {"expected_version": 2, "note": "重复终止"}, key="preg-s1-term-again"
    )
    assert_problem(repeat, 409, "ALREADY_TERMINATED")

    # After termination, a new lactation record on overlapping dates succeeds
    after_term = privacy_world.head_a1.post(
        s1_url,
        {
            "status_type": "lactation",
            "start_date": today.isoformat(),
            "end_date": (today + timedelta(days=90)).isoformat(),
        },
    )
    assert after_term.status_code == 201, after_term.text
    assert after_term.json()["effective_state"] == "active"
    assert after_term.json()["active"] is True
    new_rec_id = after_term.json()["id"]

    # 6. Non-own-ward head_nurse roles cannot register or terminate (403)
    same_ward_non_head = (
        privacy_world.dept_icu_api,
        privacy_world.nursing_a,
        privacy_world.spec_icu,
        privacy_world.nurse_self,
        privacy_world.nurse_peer,
    )
    for caller in same_ward_non_head:
        assert_problem(
            caller.post(
                s1_url,
                {
                    "status_type": "pregnancy",
                    "start_date": (today + timedelta(days=100)).isoformat(),
                    "end_date": (today + timedelta(days=120)).isoformat(),
                },
            ),
            403,
            "ROLE_FORBIDDEN",
        )
        assert_problem(
            caller.post(f"{s1_url}/{new_rec_id}/terminate", {"expected_version": 1}),
            403,
            "ROLE_FORBIDDEN",
        )

    other_scope_callers = (
        privacy_world.head_a2,
        privacy_world.dept_surg_api,
        privacy_world.head_x1,
        privacy_world.nursing_b,
    )
    for caller in other_scope_callers:
        assert_problem(
            caller.post(
                s1_url,
                {
                    "status_type": "pregnancy",
                    "start_date": (today + timedelta(days=100)).isoformat(),
                    "end_date": (today + timedelta(days=120)).isoformat(),
                },
            ),
            403,
            "WARD_FORBIDDEN",
        )
        assert_problem(
            caller.post(f"{s1_url}/{new_rec_id}/terminate", {"expected_version": 1}),
            403,
            "WARD_FORBIDDEN",
        )


def test_pregnancy_visibility_matrix_and_me_restrictions(
    privacy_world: PrivacyWorld, owner: psycopg.Connection
) -> None:
    """AC-08: pregnancy visibility matrix across all 5 roles, cross-org, and /me/restrictions."""
    today = datetime.now(WARD_TZ).date()
    s1_url = f"/wards/{privacy_world.ward_a1}/staff/{privacy_world.staff_s1}/pregnancy-lactation"
    created = privacy_world.head_a1.post(
        s1_url,
        {
            "status_type": "pregnancy",
            "start_date": (today - timedelta(days=3)).isoformat(),
            "end_date": (today + timedelta(days=30)).isoformat(),
        },
    )
    assert created.status_code == 201, created.text
    rec_id = created.json()["id"]

    # Authorized viewers -> 200
    for caller in (
        privacy_world.nurse_self,
        privacy_world.head_a1,
        privacy_world.dept_icu_api,
        privacy_world.nursing_a,
    ):
        resp = caller.get(s1_url)
        assert resp.status_code == 200, resp.text
        rows = resp.json()
        assert len(rows) == 1 and rows[0]["id"] == rec_id and rows[0]["active"] is True

    # Same-ward unauthorized viewers (nurse_peer & specialist) -> 403 PREGNANCY_PRIVACY_FORBIDDEN
    for caller in (privacy_world.nurse_peer, privacy_world.spec_icu):
        assert_problem(caller.get(s1_url), 403, "PREGNANCY_PRIVACY_FORBIDDEN")

    # Out-of-scope viewers -> 403 WARD_FORBIDDEN
    for caller in (
        privacy_world.head_a2,
        privacy_world.dept_surg_api,
        privacy_world.head_x1,
        privacy_world.nursing_b,
    ):
        assert_problem(caller.get(s1_url), 403, "WARD_FORBIDDEN")

    # /me/restrictions for nurse_self (bound), nurse_peer (bound without S001), nursing_a (unbound)
    me_self = privacy_world.nurse_self.get("/me/restrictions")
    assert me_self.status_code == 200, me_self.text
    me_self_body = me_self.json()
    assert me_self_body["bound"] is True
    assert len(me_self_body["pregnancy_lactation"]) == 1
    assert me_self_body["pregnancy_lactation"][0]["id"] == rec_id
    assert me_self_body["pregnancy_lactation"][0]["active"] is True

    me_peer = privacy_world.nurse_peer.get("/me/restrictions")
    assert me_peer.status_code == 200, me_peer.text
    assert me_peer.json()["bound"] is True
    assert me_peer.json()["pregnancy_lactation"] == []

    me_unbound = privacy_world.nursing_a.get("/me/restrictions")
    assert me_unbound.status_code == 200, me_unbound.text
    assert me_unbound.json() == {"bound": False, "pregnancy_lactation": []}

    # Grant tenant write scope to nursing_a before delegating specialist scope (P1-02).
    admin.grant_org_scope(
        owner,
        privacy_world.tenant_a,
        privacy_world.user_nursing_a,
        "tenant",
        privacy_world.tenant_a,
        "write",
    )

    # Promote nurse_self (S001) to scheduler_specialist on ward_a2 ONLY (not even ward_a1):
    # she can STILL read her own restrictions via GET /me/restrictions!
    grant = privacy_world.nursing_a.post(
        "/admin/specialist-grants",
        {
            "user_id": str(privacy_world.user_nurse_s1),
            "scopes": [
                {
                    "scope_level": "ward",
                    "scope_id": str(privacy_world.ward_a2),
                    "access_mode": "write",
                }
            ],
        },
    )
    assert grant.status_code == 201, grant.text
    assert grant.json()["role"] == "scheduler_specialist"

    me_spec_self = privacy_world.nurse_self.get("/me/restrictions")
    assert me_spec_self.status_code == 200, me_spec_self.text
    assert me_spec_self.json()["bound"] is True
    assert len(me_spec_self.json()["pregnancy_lactation"]) == 1
    assert me_spec_self.json()["pregnancy_lactation"][0]["id"] == rec_id


def test_nurse_public_views_strip_sensitive_fields_and_block_all_side_channels(
    privacy_world: PrivacyWorld, owner: psycopg.Connection, client: TestClient
) -> None:
    """AC-08 & AC-09 (P1): three-tier staff projection, masking, and side-channel blocks."""
    today = datetime.now(WARD_TZ).date()
    base = f"/wards/{privacy_world.ward_a1}"

    # 1. Populate sensitive fields on S001 and S002 + active pregnancy on S001
    assert (
        privacy_world.head_a1.patch(
            f"{base}/staff/{privacy_world.staff_s1}",
            {
                "expected_version": 1,
                "phone": "13800009999",
                "job_title": "主管护师",
                "mentor_qualified": True,
            },
        ).status_code
        == 200
    )
    assert (
        privacy_world.head_a1.patch(
            f"{base}/staff/{privacy_world.staff_s2}",
            {"expected_version": 1, "phone": "13800008888", "job_title": "护师"},
        ).status_code
        == 200
    )
    assert (
        privacy_world.head_a1.post(
            f"{base}/staff/{privacy_world.staff_s1}/pregnancy-lactation",
            {
                "status_type": "pregnancy",
                "start_date": (today - timedelta(days=2)).isoformat(),
                "end_date": (today + timedelta(days=30)).isoformat(),
            },
        ).status_code
        == 201
    )

    # 2. Private sensitive rule that triggers BOTH /rule-set/attention and /rule-notes
    secret_tag = "合成私密敏感词甲"
    put_rules = privacy_world.head_a1.put(
        base + "/rule-set",
        {
            "expected_version": 1,
            "rules": [
                {
                    "rule": {
                        "id": "private-no-night",
                        "template": "T03",
                        "priority": "hard",
                        "business_label": f"{secret_tag}标签",
                        "params": {
                            "staff": {"ids": ["S001"]},
                            "shifts": {"codes": ["N"]},
                        },
                    },
                    "meta": {
                        "source_level": "personal",
                        "reason": f"{secret_tag}理由",
                        "quote": f"{secret_tag}原话",
                        "reason_sensitive": True,
                        "valid_from": "2026-12-07",
                        "valid_until": "2026-12-10",
                        "review_on": "2026-12-01",
                    },
                }
            ],
            "note": f"{secret_tag}版本备注",
        },
    )
    assert put_rules.status_code == 201, put_rules.text

    # 3. Period 1 (published v1 + unpublished draft v2) and Period 2 (unpublished draft only)
    p1 = privacy_world.head_a1.post(
        base + "/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()
    p1_id = p1["id"]
    p1_base = f"{base}/periods/{p1_id}"

    # Requests for S001 (leave) and S002 (wish)
    assert (
        privacy_world.head_a1.post(
            p1_base + "/requests",
            {
                "staff_id": str(privacy_world.staff_s1),
                "kind": "leave",
                "start_date": "2026-12-08",
                "end_date": "2026-12-08",
            },
        ).status_code
        == 201
    )
    assert (
        privacy_world.head_a1.post(
            p1_base + "/requests",
            {
                "staff_id": str(privacy_world.staff_s2),
                "kind": "wish",
                "start_date": "2026-12-09",
                "end_date": "2026-12-09",
                "wish_mode": "prefer",
                "wish_target": "rest",
            },
        ).status_code
        == 201
    )

    # Save v1 with locks & internal note, then publish with internal pub note
    cells_v1 = {
        "S001": ["A", "休", "A", "休", "A", "休", "休"],
        "S002": ["N", "休", "A", "休", "休", "休", "休"],
    }
    v1_resp = privacy_world.head_a1.post(
        p1_base + "/rosters",
        {
            "expected_version": 0,
            "cells": cells_v1,
            "locks": [{"staff": "S001", "date": "2026-12-07"}],
            "note": "内部草稿备注甲",
        },
    )
    assert v1_resp.status_code == 201, v1_resp.text
    pub_resp = privacy_world.head_a1.post(
        p1_base + "/publish", {"expected_version": 1, "note": "内部发布备注乙"}
    )
    assert pub_resp.status_code == 200, pub_resp.text

    # Save unpublished draft v2
    cells_v2 = {
        "S001": ["A", "休", "A", "休", "A", "休", "休"],
        "S002": ["N", "休", "A", "休", "A", "休", "休"],
    }
    v2_resp = privacy_world.head_a1.post(
        p1_base + "/rosters",
        {
            "expected_version": 1,
            "cells": cells_v2,
            "note": "未发布草稿备注丙",
            "unlock_reason": "测试解锁",
        },
    )
    assert v2_resp.status_code == 201, v2_resp.text

    # Create Period 2 with ONLY an unpublished draft (must be hidden from nurse statistics!)
    p2 = privacy_world.head_a1.post(
        base + "/periods", {"start_date": "2026-12-14", "end_date": "2026-12-20"}
    ).json()
    p2_v1 = privacy_world.head_a1.post(
        f"{base}/periods/{p2['id']}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "S001": ["A", "A", "休", "休", "休", "休", "休"],
                "S002": ["N", "休", "休", "休", "休", "休", "休"],
            },
        },
    )
    assert p2_v1.status_code == 201, p2_v1.text

    # Create a solve job on unpublished Period 2 so we have a real job_id for side-channel tests
    job_resp = privacy_world.head_a1.post(f"{base}/periods/{p2['id']}/solve-jobs", {})
    assert job_resp.status_code == 202, job_resp.text
    job_id = job_resp.json()["id"]

    # Create an AI proposal with private text and force expires_at in the past (still pending in DB)
    ai_sess = privacy_world.head_a1.post(base + "/ai/sessions", {}).json()
    sid = dsh_id(owner, ai_sess["id"])
    prop = ok(
        tool(
            client,
            sid,
            "propose_rule_change",
            {
                "kind": "rule.create",
                "entry": {
                    "rule": {
                        "id": "private-prop-1",
                        "template": "T02",
                        "priority": "hard",
                        "business_label": f"{secret_tag}提议标签",
                        "params": {"shifts": {"codes": ["A"]}, "min": 1},
                    },
                    "meta": {
                        "source_level": "personal",
                        "reason": f"{secret_tag}提议理由",
                        "reason_sensitive": True,
                    },
                },
                "quote": f"{secret_tag}提议原话",
            },
        )
    )[0]
    owner.execute(
        "UPDATE proposal SET expires_at = now() - interval '1 hour' WHERE id = %s",
        (prop["proposal_id"],),
    )

    # --- A. Three-tier staff projection ---
    nurse_staff_list = privacy_world.nurse_peer.get(base + "/staff")
    assert nurse_staff_list.status_code == 200, nurse_staff_list.text
    by_code = {s["code"]: s for s in nurse_staff_list.json()}
    assert set(by_code["S001"]) == {"id", "code", "name", "archived"}
    for forbidden_key in (
        "labels",
        "phone",
        "job_title",
        "employee_no",
        "target_minutes",
        "long_absences",
        "pools",
        "sites",
        "employment_start",
        "employment_end",
        "mentor_qualified",
        "pregnancy_lactation",
        "paid_minutes",
    ):
        assert forbidden_key not in by_code["S001"], forbidden_key
    assert "13800009999" not in nurse_staff_list.text
    assert "N3" not in nurse_staff_list.text
    assert "主管护师" not in nurse_staff_list.text
    assert "pregnancy" not in json.dumps(by_code["S001"], ensure_ascii=False)
    # Self entry for nurse_peer (S002) includes own phone and own pregnancy_lactation summary
    assert by_code["S002"]["phone"] == "13800008888"
    assert by_code["S002"]["pregnancy_lactation"] is None
    assert "labels" not in by_code["S002"]

    nurse_s1_detail = privacy_world.nurse_peer.get(f"{base}/staff/{privacy_world.staff_s1}")
    assert nurse_s1_detail.status_code == 200, nurse_s1_detail.text
    assert set(nurse_s1_detail.json()) == {"id", "code", "name", "archived"}

    # Specialist sees scheduling fields (labels, mentor_qualified) but NOT peer phone/pregnancy
    spec_staff = privacy_world.spec_icu.get(base + "/staff")
    assert spec_staff.status_code == 200, spec_staff.text
    spec_s1 = next(s for s in spec_staff.json() if s["code"] == "S001")
    assert spec_s1["labels"] == ["ICU", "N3"]
    assert spec_s1["mentor_qualified"] is True
    assert "phone" not in spec_s1
    assert "pregnancy_lactation" not in spec_s1
    assert "13800009999" not in spec_staff.text
    assert "pregnancy" not in spec_staff.text

    # Managers (head_a1, dept_icu, nursing_a) see full profile + active pregnancy summary
    for mgr in (privacy_world.head_a1, privacy_world.dept_icu_api, privacy_world.nursing_a):
        mgr_staff = mgr.get(f"{base}/staff/{privacy_world.staff_s1}")
        assert mgr_staff.status_code == 200, mgr_staff.text
        body = mgr_staff.json()
        assert body["phone"] == "13800009999"
        assert body["job_title"] == "主管护师"
        assert body["mentor_qualified"] is True
        assert body["pregnancy_lactation"]["status_type"] == "pregnancy"
        assert body["pregnancy_lactation"]["active"] is True

    # --- B. Published roster projection & draft blocking ---
    nurse_versions = privacy_world.nurse_peer.get(p1_base + "/rosters")
    assert nurse_versions.status_code == 200, nurse_versions.text
    nv_list = nurse_versions.json()
    assert [v["version"] for v in nv_list] == [1]
    assert "note" not in nv_list[0]
    assert "内部草稿备注甲" not in nurse_versions.text
    assert "未发布草稿备注丙" not in nurse_versions.text

    nurse_v1 = privacy_world.nurse_peer.get(p1_base + "/rosters/1")
    assert nurse_v1.status_code == 200, nurse_v1.text
    nv1_body = nurse_v1.json()
    assert "note" not in nv1_body
    assert "locks" not in nv1_body
    assert "paid_minutes" not in nurse_v1.text
    assert "内部草稿备注甲" not in nurse_v1.text
    n_assign = next(
        a for a in nv1_body["assignments"] if a["staff"] == "S002" and a["shift_code"] == "N"
    )
    a_assign = next(
        a for a in nv1_body["assignments"] if a["staff"] == "S001" and a["shift_code"] == "A"
    )
    assert "paid_minutes" not in n_assign
    assert n_assign["scheduled_minutes"] == 600  # 22:00-08:00, NOT paid_minutes=420
    assert a_assign["scheduled_minutes"] == 480

    # Draft version 2 blocked with 403 ROSTER_NOT_PUBLISHED (read & export)
    assert_problem(
        privacy_world.nurse_peer.get(p1_base + "/rosters/2"), 403, "ROSTER_NOT_PUBLISHED"
    )
    assert_problem(
        privacy_world.nurse_peer.get(p1_base + "/rosters/2/export.xlsx"),
        403,
        "ROSTER_NOT_PUBLISHED",
    )
    # Published version 1 export allowed (200) and audited
    pub_xlsx = privacy_world.nurse_peer.get(p1_base + "/rosters/1/export.xlsx")
    assert pub_xlsx.status_code == 200, pub_xlsx.text

    # Publications strip note for nurse
    pubs = privacy_world.nurse_peer.get(p1_base + "/publications")
    assert pubs.status_code == 200, pubs.text
    assert len(pubs.json()) == 1
    assert pubs.json()[0]["note"] is None
    assert "内部发布备注乙" not in pubs.text

    # --- C. Statistics JSON & Excel (published only, scheduled_minutes, audited) ---
    stats = privacy_world.nurse_peer.get(
        base + "/statistics", params={"from": "2026-12-01", "to": "2026-12-31"}
    )
    assert stats.status_code == 200, stats.text
    assert "paid_minutes" not in stats.text
    st_body = stats.json()
    assert [p["id"] for p in st_body["periods"]] == [p1_id]  # draft Period 2 excluded!
    # S002 in p1 has 1x N (600 min) + 1x A (480 min) = 1080 scheduled_minutes (NOT 420+480=900)
    assert st_body["staff"]["S002"]["scheduled_minutes"] == 1080
    assert "paid_minutes" not in st_body["staff"]["S002"]
    assert "target_minutes" not in st_body["staff"]["S002"]
    assert "labels" not in st_body["staff"]["S002"]

    stats_xlsx = privacy_world.nurse_peer.get(
        base + "/statistics.xlsx", params={"from": "2026-12-01", "to": "2026-12-31"}
    )
    assert stats_xlsx.status_code == 200, stats_xlsx.text
    wb = load_workbook(io.BytesIO(stats_xlsx.content))
    summary = wb["汇总"]
    rows_by_code = {
        summary.cell(row=r, column=2).value: [
            summary.cell(row=r, column=c).value for c in range(1, summary.max_column + 1)
        ]
        for r in range(3, summary.max_row + 1)
    }
    assert rows_by_code["S002"][2] == 18.0  # 1080 / 60 = 18.0h scheduled (NOT 15.0h paid!)
    wb_text = json.dumps(
        [[cell.value for cell in row] for sheet in wb.worksheets for row in sheet.iter_rows()],
        ensure_ascii=False,
    )
    assert "13800009999" not in wb_text
    assert "主管护师" not in wb_text
    assert "pregnancy" not in wb_text
    assert "2026-12-14" not in wb_text  # draft Period 2 excluded from Excel too!

    # Verify both nurse exports were audited
    export_events = owner.execute(
        "SELECT action, actor_user_id FROM audit_event WHERE ward_id = %s "
        "AND action IN ('roster.export', 'statistics.export')",
        (privacy_world.ward_a1,),
    ).fetchall()
    assert ("roster.export", privacy_world.user_nurse_s2) in export_events
    assert ("statistics.export", privacy_world.user_nurse_s2) in export_events

    # --- D. All side-channels blocked with 403 ROLE_FORBIDDEN ---
    assert_problem(
        privacy_world.nurse_peer.get(p1_base + "/rosters/1/diff/2"), 403, "ROLE_FORBIDDEN"
    )
    assert_problem(privacy_world.nurse_peer.get(p1_base + "/solve-jobs"), 403, "ROLE_FORBIDDEN")
    assert_problem(
        privacy_world.nurse_peer.get(f"{base}/solve-jobs/{job_id}"), 403, "ROLE_FORBIDDEN"
    )
    assert_problem(
        privacy_world.nurse_peer.get(f"{base}/solve-jobs/{job_id}/input"), 403, "ROLE_FORBIDDEN"
    )
    assert_problem(
        privacy_world.nurse_peer.get(p1_base + "/rosters/1/quality"), 403, "ROLE_FORBIDDEN"
    )
    # Peer explain & draft explain -> 403 ROLE_FORBIDDEN; own published explain -> 200
    assert_problem(
        privacy_world.nurse_peer.get(
            p1_base + "/rosters/1/explain", params={"staff": "S001", "date": "2026-12-07"}
        ),
        403,
        "ROLE_FORBIDDEN",
    )
    assert_problem(
        privacy_world.nurse_peer.get(
            p1_base + "/rosters/2/explain", params={"staff": "S002", "date": "2026-12-07"}
        ),
        403,
        "ROLE_FORBIDDEN",
    )
    own_explain = privacy_world.nurse_peer.get(
        p1_base + "/rosters/1/explain", params={"staff": "S002", "date": "2026-12-07"}
    )
    assert own_explain.status_code == 200, own_explain.text
    assert secret_tag not in own_explain.text

    assert_problem(
        privacy_world.nurse_peer.get(
            p1_base + "/cover-candidates",
            params={"date": "2026-12-07", "shift_code": "A", "absent": "S001"},
        ),
        403,
        "ROLE_FORBIDDEN",
    )
    assert_problem(
        privacy_world.nurse_peer.get(
            p1_base + "/swap-candidates",
            params={"staff": "S001", "date": "2026-12-07"},
        ),
        403,
        "ROLE_FORBIDDEN",
    )
    assert_problem(privacy_world.nurse_peer.get(base + "/audit-events"), 403, "ROLE_FORBIDDEN")
    assert_problem(privacy_world.spec_icu.get(base + "/audit-events"), 403, "ROLE_FORBIDDEN")
    assert privacy_world.head_a1.get(base + "/audit-events").status_code == 200
    assert privacy_world.dept_icu_api.get(base + "/audit-events").status_code == 200
    assert privacy_world.nursing_a.get(base + "/audit-events").status_code == 200

    assert_problem(privacy_world.nurse_peer.get(base + "/patterns"), 403, "ROLE_FORBIDDEN")
    assert_problem(
        privacy_world.nurse_peer.post(
            p1_base + "/rosters/validate",
            {"base_version": 1, "cells": cells_v1},
        ),
        403,
        "ROLE_FORBIDDEN",
    )
    dummy_xlsx = _xlsx_bytes([["E999", "合成"]], ["工号", "姓名"])
    assert_problem(
        _upload(privacy_world.nurse_peer, base + "/staff-import/preview", dummy_xlsx),
        403,
        "ROLE_FORBIDDEN",
    )
    assert_problem(
        _upload(privacy_world.nurse_peer, base + "/history-import/preview", dummy_xlsx),
        403,
        "ROLE_FORBIDDEN",
    )

    # --- E. Requests filtered to self; rule attention/notes & AI proposals masked ---
    nurse_reqs = privacy_world.nurse_peer.get(p1_base + "/requests")
    assert nurse_reqs.status_code == 200, nurse_reqs.text
    assert [r["staff_code"] for r in nurse_reqs.json()] == ["S002"]

    nurse_attn = privacy_world.nurse_peer.get(
        base + "/rule-set/attention", params={"on": "2026-12-01"}
    )
    assert nurse_attn.status_code == 200, nurse_attn.text
    assert len(nurse_attn.json()["items"]) >= 1
    assert secret_tag not in nurse_attn.text

    spec_attn = privacy_world.spec_icu.get(
        base + "/rule-set/attention", params={"on": "2026-12-01"}
    )
    assert spec_attn.status_code == 200 and secret_tag not in spec_attn.text

    head_attn = privacy_world.head_a1.get(base + "/rule-set/attention", params={"on": "2026-12-01"})
    assert head_attn.status_code == 200 and f"{secret_tag}标签" in head_attn.text

    nurse_notes = privacy_world.nurse_peer.get(p1_base + "/rule-notes")
    assert nurse_notes.status_code == 200, nurse_notes.text
    assert len(nurse_notes.json()["notices"]) == 1
    assert secret_tag not in nurse_notes.text

    spec_notes = privacy_world.spec_icu.get(p1_base + "/rule-notes")
    assert spec_notes.status_code == 200 and secret_tag not in spec_notes.text

    nurse_props = privacy_world.nurse_peer.get(base + "/ai/proposals")
    assert nurse_props.status_code == 200, nurse_props.text
    assert secret_tag not in nurse_props.text
    p_card = next(p for p in nurse_props.json() if p["id"] == prop["proposal_id"])
    assert p_card["status"] == "expired"  # projected in memory without triggering write RLS
    assert p_card["quote"] is None
    assert p_card["draft"]["meta"]["reason"] == "个人原因"


def test_staff_import_optional_new_columns_and_legacy_preservation(
    privacy_world: PrivacyWorld,
) -> None:
    """AC-06 & AC-09: staff import supports optional new columns without breaking legacy files."""
    base = f"/wards/{privacy_world.ward_a1}"
    cfg_ver = privacy_world.head_a1.get(base).json()["config_version"]

    # Import with the 3 new optional columns: update S001 and create E0099
    legacy_header = [
        "工号",
        "姓名",
        "代号",
        "层级",
        "技能标签",
        "人员池",
        "可去院区",
        "在册开始",
        "在册结束",
        "周期目标工时（小时）",
    ]
    ext_header = [*legacy_header, "手机号", "职称", "带教资格"]
    bad_file = _xlsx_bytes(
        [
            [
                "E0001",
                "合成护士甲",
                None,
                "N3",
                "ICU",
                "轮转",
                None,
                None,
                None,
                160,
                "not-a-phone",
                "主管护师",
                "是",
            ]
        ],
        ext_header,
    )
    bad_prev = _upload(privacy_world.head_a1, base + "/staff-import/preview", bad_file)
    assert bad_prev.status_code == 200, bad_prev.text
    assert any(e["column"] == "手机号" for e in bad_prev.json()["errors"])

    good_file = _xlsx_bytes(
        [
            [
                "E0001",
                "合成护士甲",
                None,
                "N3",
                "ICU",
                "轮转",
                None,
                None,
                None,
                160,
                "13800004444",
                "副主任护师",
                "是",
            ],
            [
                "E0099",
                "合成导入新人",
                None,
                "N1",
                None,
                "轮转",
                None,
                None,
                None,
                None,
                "13800005555",
                "护师",
                "否",
            ],
        ],
        ext_header,
    )
    prev = _upload(privacy_world.head_a1, base + "/staff-import/preview", good_file)
    assert prev.status_code == 200, prev.text
    assert prev.json()["errors"] == []
    assert prev.json()["create"] == 1 and prev.json()["update"] == 1

    committed = _upload(
        privacy_world.head_a1,
        base + "/staff-import/commit",
        good_file,
        data={"expected_version": cfg_ver},
        key="import-ext-1",
    )
    assert committed.status_code == 200, committed.text

    s1 = privacy_world.head_a1.get(f"{base}/staff/{privacy_world.staff_s1}").json()
    assert s1["phone"] == "13800004444"
    assert s1["job_title"] == "副主任护师"
    assert s1["mentor_qualified"] is True

    # Legacy 10-column file without the 3 new columns must not wipe existing optional fields
    legacy_file = _xlsx_bytes(
        [["E0001", "合成护士甲改名", None, "N3", "ICU", "轮转", None, None, None, 160]],
        legacy_header,
    )
    legacy_prev = _upload(privacy_world.head_a1, base + "/staff-import/preview", legacy_file)
    assert legacy_prev.status_code == 200, legacy_prev.text
    upd = next(c for c in legacy_prev.json()["changes"] if c["action"] == "update")
    assert upd["fields"] == ["name"]
    committed2 = _upload(
        privacy_world.head_a1,
        base + "/staff-import/commit",
        legacy_file,
        data={"expected_version": committed.json()["config_version"]},
        key="import-legacy-2",
    )
    assert committed2.status_code == 200, committed2.text
    s1_after = privacy_world.head_a1.get(f"{base}/staff/{privacy_world.staff_s1}").json()
    assert s1_after["name"] == "合成护士甲改名"
    assert s1_after["phone"] == "13800004444"
    assert s1_after["job_title"] == "副主任护师"
    assert s1_after["mentor_qualified"] is True
