"""S34 T1 (AC-01): batch-edit & copy-from-week API tests."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import psycopg
from conftest import Api, World, assert_problem
from fastapi.testclient import TestClient
from wardkit import OFF, A, N, small_ward

from nsched_api import admin

STANDBY_SB = {
    "code": "SB",
    "display_name": "病区备班",
    "color": "#13c2c2",
    "state": "work",
    "segments": [{"start": "16:00", "end": "20:00", "day_offset": 0}],
    "paid_minutes": 0,
    "tags": ["standby"],
    "counts_as_work_day": False,
    "counts_as_rest_day": False,
}

ONCALL_T2 = {
    "code": "OC2",
    "display_name": "大科二线听班",
    "color": "#fa8c16",
    "state": "work",
    "segments": [{"start": "18:00", "end": "08:00", "day_offset": 0}],
    "paid_minutes": 0,
    "tags": ["oncall_tier2"],
    "counts_as_work_day": False,
    "counts_as_rest_day": False,
}


def _create_period(
    api: Api, ward_id: str | uuid.UUID, start: str, end: str, *, approval_required: bool = False
) -> dict[str, Any]:
    r = api.post(
        f"/wards/{ward_id}/periods",
        {"start_date": start, "end_date": end, "approval_required": approval_required},
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_batch_edit_three_strategies_lock_protection_and_lossless_oncall(
    head: Api, owner: psycopg.Connection, world: World
) -> None:
    ward = small_ward(head, world, n_staff=3, rules=[], extra_shifts=(STANDBY_SB,))
    period = _create_period(head, ward.ward_id, "2026-11-02", "2026-11-08")
    base = f"{ward.base}/periods/{period['id']}"
    s0, s1, s2 = ward.code_of(0), ward.code_of(1), ward.code_of(2)

    # 1) dry_run=True without Idempotency-Key on blank period (expected_version=0)
    dry = head.post(
        f"{base}/rosters/batch-edit",
        {
            "expected_version": 0,
            "action": "fill",
            "shift_code": "A",
            "strategy": "empty_only",
            "cells": [
                {"staff": s0, "date": "2026-11-02"},
                {"staff": s1, "date": "2026-11-02"},
            ],
            "dry_run": True,
        },
        key=None,
    )
    assert dry.status_code == 200, dry.text
    dry_body = dry.json()
    assert dry_body["dry_run"] is True
    assert dry_body["applied_count"] == 2
    assert dry_body["skipped_locked_count"] == 0
    assert head.get(base).json()["roster_version"] == 0
    idem_cnt = owner.execute("SELECT count(*) FROM idempotency_record").fetchone()
    # Only setup writes exist; no batch_edit audit
    audit_cnt = owner.execute(
        "SELECT count(*) FROM audit_event WHERE action = 'roster.batch_edit'"
    ).fetchone()
    assert audit_cnt is not None and audit_cnt[0] == 0
    assert idem_cnt is not None

    # 2) expected_version=0 real write creates v1
    v1_resp = head.post(
        f"{base}/rosters/batch-edit",
        {
            "expected_version": 0,
            "action": "fill",
            "shift_code": "A",
            "strategy": "empty_only",
            "cells": [
                {"staff": s0, "date": "2026-11-02"},
                {"staff": s1, "date": "2026-11-02"},
            ],
            "dry_run": False,
            "note": "首次批量填白班",
        },
    )
    assert v1_resp.status_code == 201, v1_resp.text
    v1 = v1_resp.json()
    assert v1["version"] == 1
    assert v1["no_op"] is False
    assert v1["applied_count"] == 2

    # 3) Save v2 with:
    # - (s0, 11-02): primary A + locked
    # - (s0, 11-03): primary 休 (rest)
    # - (s1, 11-02): primary A (unlocked)
    # - (s1, 11-03): empty primary + standby SB
    # - (s2, 11-02): empty primary + no standby
    # - (s2, 11-03): primary A + standby SB
    v2_resp = head.post(
        f"{base}/rosters",
        {
            "expected_version": 1,
            "assignments": [
                {"staff": s0, "date": "2026-11-02", "slot": "primary", "shift_code": "A"},
                {"staff": s0, "date": "2026-11-03", "slot": "primary", "shift_code": "休"},
                {"staff": s1, "date": "2026-11-02", "slot": "primary", "shift_code": "A"},
                {"staff": s1, "date": "2026-11-03", "slot": "standby", "shift_code": "SB"},
                {"staff": s2, "date": "2026-11-03", "slot": "primary", "shift_code": "A"},
                {"staff": s2, "date": "2026-11-03", "slot": "standby", "shift_code": "SB"},
            ],
            "locks": [{"staff": s0, "date": "2026-11-02"}],
        },
    )
    assert v2_resp.status_code == 201, v2_resp.text
    assert v2_resp.json()["version"] == 2

    all_six = [
        {"staff": s0, "date": "2026-11-02"},  # locked A
        {"staff": s0, "date": "2026-11-03"},  # rest 休
        {"staff": s1, "date": "2026-11-02"},  # work A
        {"staff": s1, "date": "2026-11-03"},  # empty primary + standby SB
        {"staff": s2, "date": "2026-11-02"},  # pure empty
        {"staff": s2, "date": "2026-11-03"},  # work A + standby SB
    ]

    # 4) Strategy empty_only (dry_run=True): only (s2, 11-02) should be applied
    r_empty = head.post(
        f"{base}/rosters/batch-edit",
        {
            "expected_version": 2,
            "action": "fill",
            "shift_code": "N",
            "strategy": "empty_only",
            "cells": all_six,
            "dry_run": True,
        },
        key=None,
    )
    assert r_empty.status_code == 200, r_empty.text
    b_empty = r_empty.json()
    assert b_empty["applied_count"] == 1
    assert b_empty["skipped_locked_count"] == 1
    assert b_empty["skipped_filled_count"] == 4
    assert b_empty["skipped_locked"] == [{"staff": s0, "date": "2026-11-02"}]

    # 5) Strategy skip_filled (dry_run=True): (s0, 11-03) rest + (s2, 11-02) empty -> 2 applied
    r_skip = head.post(
        f"{base}/rosters/batch-edit",
        {
            "expected_version": 2,
            "action": "fill",
            "shift_code": "N",
            "strategy": "skip_filled",
            "cells": all_six,
            "dry_run": True,
        },
        key=None,
    )
    assert r_skip.status_code == 200, r_skip.text
    b_skip = r_skip.json()
    assert b_skip["applied_count"] == 2
    assert b_skip["skipped_locked_count"] == 1
    assert b_skip["skipped_filled_count"] == 3

    # 6) Strategy override fill N (real write with idempotency key):
    # 5 unlocked cells written, 1 locked skipped; BOTH SB standby assignments MUST remain intact!
    idem_key = str(uuid.uuid4())
    r_over = head.post(
        f"{base}/rosters/batch-edit",
        {
            "expected_version": 2,
            "action": "fill",
            "shift_code": "N",
            "strategy": "override",
            "cells": all_six,
            "dry_run": False,
        },
        key=idem_key,
    )
    assert r_over.status_code == 201, r_over.text
    b_over = r_over.json()
    assert b_over["version"] == 3
    assert b_over["applied_count"] == 5
    assert b_over["skipped_locked_count"] == 1
    assert b_over["no_op"] is False

    # Replay same idempotency key -> identical response, no v4 created
    r_replay = head.post(
        f"{base}/rosters/batch-edit",
        {
            "expected_version": 2,
            "action": "fill",
            "shift_code": "N",
            "strategy": "override",
            "cells": all_six,
            "dry_run": False,
        },
        key=idem_key,
    )
    assert r_replay.status_code == 201
    assert r_replay.headers.get("Idempotent-Replayed") == "true"
    assert r_replay.json()["version"] == 3

    v3 = head.get(f"{base}/rosters/3").json()
    assert v3["cells"][s0][0] == "A"  # locked cell untouched
    assert v3["cells"][s0][1] == "N"
    assert v3["cells"][s1][0] == "N"
    assert v3["cells"][s1][1] == "N"
    assert v3["cells"][s2][0] == "N"
    assert v3["cells"][s2][1] == "N"
    sb_items = [a for a in v3["assignments"] if a["slot"] == "standby"]
    assert {(a["staff"], a["date"], a["shift_code"]) for a in sb_items} == {
        (s1, "2026-11-03", "SB"),
        (s2, "2026-11-03", "SB"),
    }

    # 7) Action clear with override: clears unlocked primary cells, keeps locked cell & SB oncall
    r_clear = head.post(
        f"{base}/rosters/batch-edit",
        {
            "expected_version": 3,
            "action": "clear",
            "strategy": "override",
            "cells": [
                {"staff": s0, "date": "2026-11-02"},  # locked
                {"staff": s2, "date": "2026-11-03"},  # has primary N + standby SB
            ],
            "dry_run": False,
        },
    )
    assert r_clear.status_code == 201, r_clear.text
    assert r_clear.json()["version"] == 4
    v4 = head.get(f"{base}/rosters/4").json()
    assert v4["cells"][s0][0] == "A"
    assert v4["cells"][s2][1] == ""
    sb_v4 = [a for a in v4["assignments"] if a["slot"] == "standby"]
    assert {(a["staff"], a["date"], a["shift_code"]) for a in sb_v4} == {
        (s1, "2026-11-03", "SB"),
        (s2, "2026-11-03", "SB"),
    }

    # 8) No-op when only locked cell targeted -> 200, no_op=True, version=None
    r_noop = head.post(
        f"{base}/rosters/batch-edit",
        {
            "expected_version": 4,
            "action": "fill",
            "shift_code": "A",
            "strategy": "override",
            "cells": [{"staff": s0, "date": "2026-11-02"}],
            "dry_run": False,
        },
    )
    assert r_noop.status_code == 200, r_noop.text
    assert r_noop.json()["no_op"] is True
    assert r_noop.json()["version"] is None
    assert head.get(base).json()["roster_version"] == 4

    # 9) Optimistic lock conflict -> 409 VERSION_CONFLICT
    r_conf = head.post(
        f"{base}/rosters/batch-edit",
        {
            "expected_version": 1,
            "action": "fill",
            "shift_code": "A",
            "strategy": "override",
            "cells": [{"staff": s2, "date": "2026-11-02"}],
            "dry_run": False,
        },
    )
    assert_problem(r_conf, 409, "VERSION_CONFLICT")

    # 10) Audit event recorded
    audit_rows = owner.execute(
        "SELECT action FROM audit_event WHERE action = 'roster.batch_edit'"
    ).fetchall()
    assert len(audit_rows) == 3  # v1, v3, v4


def test_batch_edit_and_copy_published_period_blocked(head: Api, world: World) -> None:
    ward = small_ward(head, world, n_staff=2, rules=[])
    p1 = _create_period(head, ward.ward_id, "2026-11-02", "2026-11-08")
    p2 = _create_period(head, ward.ward_id, "2026-11-09", "2026-11-15")
    s0, s1 = ward.code_of(0), ward.code_of(1)

    for p in (p1, p2):
        r = head.post(
            f"{ward.base}/periods/{p['id']}/rosters",
            {"expected_version": 0, "cells": {s0: ["A"] * 7, s1: ["休"] * 7}},
        )
        assert r.status_code == 201, r.text
    pub = head.post(f"{ward.base}/periods/{p2['id']}/publish", {"expected_version": 1})
    assert pub.status_code == 200, pub.text

    # batch-edit on published period -> 409 PERIOD_PUBLISHED
    b_resp = head.post(
        f"{ward.base}/periods/{p2['id']}/rosters/batch-edit",
        {
            "expected_version": 1,
            "action": "fill",
            "shift_code": "N",
            "strategy": "override",
            "cells": [{"staff": s0, "date": "2026-11-09"}],
        },
    )
    assert_problem(b_resp, 409, "PERIOD_PUBLISHED")

    # copy-from-week into published period -> 409 PERIOD_PUBLISHED
    c_resp = head.post(
        f"{ward.base}/periods/{p2['id']}/rosters/copy-from-week",
        {
            "expected_version": 1,
            "source_period_id": p1["id"],
            "strategy": "override",
        },
    )
    assert_problem(c_resp, 409, "PERIOD_PUBLISHED")


def test_copy_from_week_guards_cross_month_and_oncall_rebind(
    owner: psycopg.Connection, client: TestClient, world: World, head: Api
) -> None:
    dept = admin.create_department(owner, world.tenant, "D_INT", "内科大科")
    owner.execute("UPDATE ward SET department_id = %s WHERE id = %s", (dept, world.ward))
    dept_head_id = admin.create_user(owner, world.tenant, "科护士长", "dept_head_nurse")
    admin.grant_org_scope(owner, world.tenant, dept_head_id, "department", dept, "write")
    dept_head = Api(client, admin.issue_token(owner, dept_head_id))

    ward = small_ward(head, world, n_staff=2, rules=[], extra_shifts=(STANDBY_SB, ONCALL_T2))
    s0, s1 = ward.code_of(0), ward.code_of(1)

    p_nov = _create_period(head, ward.ward_id, "2026-11-23", "2026-11-29")
    p_dec = _create_period(head, ward.ward_id, "2026-12-07", "2026-12-13")
    p_14d = _create_period(head, ward.ward_id, "2026-12-14", "2026-12-27")

    # Source has no roster -> 409 SOURCE_NO_ROSTER
    r_no = head.post(
        f"{ward.base}/periods/{p_dec['id']}/rosters/copy-from-week",
        {"expected_version": 0, "source_period_id": p_nov["id"], "allow_cross_month": True},
    )
    assert_problem(r_no, 409, "SOURCE_NO_ROSTER")

    # Same period -> 422 COPY_SAME_PERIOD
    r_same = head.post(
        f"{ward.base}/periods/{p_nov['id']}/rosters/copy-from-week",
        {"expected_version": 0, "source_period_id": p_nov["id"]},
    )
    assert_problem(r_same, 422, "COPY_SAME_PERIOD")

    # Save source roster with primary + standby + department-scoped oncall_tier2 (by dept_head)
    src_save = dept_head.post(
        f"{ward.base}/periods/{p_nov['id']}/rosters",
        {
            "expected_version": 0,
            "assignments": [
                {"staff": s0, "date": "2026-11-23", "slot": "primary", "shift_code": "A"},
                {"staff": s1, "date": "2026-11-23", "slot": "primary", "shift_code": "休"},
                {"staff": s0, "date": "2026-11-23", "slot": "standby", "shift_code": "SB"},
                {
                    "staff": s1,
                    "date": "2026-11-24",
                    "slot": "oncall_tier2",
                    "shift_code": "OC2",
                    "service_scope": {"level": "department", "id": str(dept)},
                },
            ],
        },
    )
    assert src_save.status_code == 201, src_save.text
    src_v1 = dept_head.get(f"{ward.base}/periods/{p_nov['id']}/rosters/1").json()
    src_ids = {a["assignment_id"] for a in src_v1["assignments"]}

    # Length mismatch -> 422 COPY_PERIOD_LENGTH_MISMATCH
    r_len = head.post(
        f"{ward.base}/periods/{p_14d['id']}/rosters/copy-from-week",
        {"expected_version": 0, "source_period_id": p_nov["id"], "allow_cross_month": True},
    )
    assert_problem(r_len, 422, "COPY_PERIOD_LENGTH_MISMATCH")

    # Cross-month dry_run=True -> 200 with cross_month=True and counts
    r_dry = head.post(
        f"{ward.base}/periods/{p_dec['id']}/rosters/copy-from-week",
        {
            "expected_version": 0,
            "source_period_id": p_nov["id"],
            "strategy": "empty_only",
            "allow_cross_month": False,
            "include_oncall": True,
            "dry_run": True,
        },
        key=None,
    )
    assert r_dry.status_code == 200, r_dry.text
    dry = r_dry.json()
    assert dry["cross_month"] is True
    assert dry["source_months"] == ["2026-11"]
    assert dry["target_months"] == ["2026-12"]
    assert dry["skipped_forbidden_scope_count"] == 1  # head_nurse lacks dept write scope for OC2

    # Cross-month dry_run=False without allow_cross_month -> 422 CROSS_MONTH_COPY_CONFIRM_REQUIRED
    r_cm = head.post(
        f"{ward.base}/periods/{p_dec['id']}/rosters/copy-from-week",
        {
            "expected_version": 0,
            "source_period_id": p_nov["id"],
            "allow_cross_month": False,
            "include_oncall": True,
            "dry_run": False,
        },
    )
    assert_problem(r_cm, 422, "CROSS_MONTH_COPY_CONFIRM_REQUIRED")

    # Cross-month with allow_cross_month=True: skips OC2, copies SB with new assignment_id
    r_ok = head.post(
        f"{ward.base}/periods/{p_dec['id']}/rosters/copy-from-week",
        {
            "expected_version": 0,
            "source_period_id": p_nov["id"],
            "allow_cross_month": True,
            "include_oncall": True,
            "dry_run": False,
        },
    )
    assert r_ok.status_code == 201, r_ok.text
    ok_body = r_ok.json()
    assert ok_body["version"] == 1
    assert ok_body["previous_version"] == 0
    assert ok_body["cross_month"] is True
    assert ok_body["skipped_forbidden_scope_count"] == 1

    dst_v1 = head.get(f"{ward.base}/periods/{p_dec['id']}/rosters/1").json()
    assert dst_v1["cells"][s0][0] == "A"
    assert dst_v1["cells"][s1][0] == "休"
    dst_ids = {a["assignment_id"] for a in dst_v1["assignments"]}
    assert dst_ids.isdisjoint(src_ids)  # all assignment_ids regenerated
    assert any(
        a["slot"] == "standby"
        and a["shift_code"] == "SB"
        and a["service_scope"] == {"level": "ward", "id": ward.ward_id}
        for a in dst_v1["assignments"]
    )
    assert not any(a["slot"] == "oncall_tier2" for a in dst_v1["assignments"])

    # Audit event recorded with cross_month=True
    audit_row = owner.execute(
        "SELECT detail FROM audit_event "
        "WHERE action = 'roster.copy_from_week' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert audit_row is not None
    assert audit_row[0]["cross_month"] is True


def test_cross_ward_copy_permissions_for_specialist_nurse_and_foreign(
    owner: psycopg.Connection, client: TestClient, world: World, head: Api, nurse: Api
) -> None:
    dept = admin.create_department(owner, world.tenant, "D_SURG", "外科大科")
    owner.execute(
        "UPDATE ward SET department_id = %s WHERE id = ANY(%s)",
        (dept, [world.ward, world.sibling_ward]),
    )
    # Setup shifts & staff on both wards with matching staff code S01
    for w_id in (world.ward, world.sibling_ward):
        tmp_user = admin.create_user(owner, world.tenant, f"tmp-{w_id}", "head_nurse", [w_id])
        tmp_api = Api(client, admin.issue_token(owner, tmp_user))
        for s in (A, N, OFF):
            assert tmp_api.post(f"/wards/{w_id}/shift-types", s).status_code == 201
        assert (
            tmp_api.post(
                f"/wards/{w_id}/staff",
                {"code": "S01", "employee_no": f"E{str(w_id)[:4]}", "name": "护士一"},
            ).status_code
            == 201
        )
        assert (
            tmp_api.put(f"/wards/{w_id}/rule-set", {"expected_version": 0, "rules": []}).status_code
            == 201
        )

    # Specialist with write on both wards, but allow_cross_ward_copy=False
    spec_no_copy_id = admin.create_user(owner, world.tenant, "专员无跨区", "scheduler_specialist")
    admin.grant_org_scope(
        owner,
        world.tenant,
        spec_no_copy_id,
        "ward",
        world.ward,
        "write",
        allow_cross_ward_copy=False,
    )
    admin.grant_org_scope(
        owner,
        world.tenant,
        spec_no_copy_id,
        "ward",
        world.sibling_ward,
        "write",
        allow_cross_ward_copy=False,
    )
    spec_no_copy = Api(client, admin.issue_token(owner, spec_no_copy_id))

    # Specialist with allow_cross_ward_copy=True on both wards
    spec_ok_id = admin.create_user(owner, world.tenant, "专员可跨区", "scheduler_specialist")
    admin.grant_org_scope(
        owner, world.tenant, spec_ok_id, "ward", world.ward, "write", allow_cross_ward_copy=True
    )
    admin.grant_org_scope(
        owner,
        world.tenant,
        spec_ok_id,
        "ward",
        world.sibling_ward,
        "write",
        allow_cross_ward_copy=True,
    )
    spec_ok = Api(client, admin.issue_token(owner, spec_ok_id))

    p_src = _create_period(spec_ok, world.ward, "2026-11-02", "2026-11-08")
    p_dst = _create_period(spec_ok, world.sibling_ward, "2026-11-09", "2026-11-15")
    assert (
        spec_ok.post(
            f"/wards/{world.ward}/periods/{p_src['id']}/rosters",
            {"expected_version": 0, "cells": {"S01": ["A", "A", "休", "A", "A", "休", "休"]}},
        ).status_code
        == 201
    )

    # Nurse -> 403 ROLE_FORBIDDEN on batch-edit and copy-from-week
    assert_problem(
        nurse.post(
            f"/wards/{world.ward}/periods/{p_src['id']}/rosters/batch-edit",
            {
                "expected_version": 1,
                "action": "fill",
                "shift_code": "A",
                "cells": [{"staff": "S01", "date": "2026-11-02"}],
            },
        ),
        403,
        "ROLE_FORBIDDEN",
    )
    assert_problem(
        nurse.post(
            f"/wards/{world.ward}/periods/{p_src['id']}/rosters/copy-from-week",
            {"expected_version": 1, "source_period_id": p_dst["id"]},
        ),
        403,
        "ROLE_FORBIDDEN",
    )

    # Specialist without cross_ward_copy -> 403 CROSS_WARD_COPY_FORBIDDEN
    assert_problem(
        spec_no_copy.post(
            f"/wards/{world.sibling_ward}/periods/{p_dst['id']}/rosters/copy-from-week",
            {
                "expected_version": 0,
                "source_ward_id": str(world.ward),
                "source_period_id": p_src["id"],
            },
        ),
        403,
        "CROSS_WARD_COPY_FORBIDDEN",
    )

    # Specialist with cross_ward_copy -> 201 succeeds
    r_ok = spec_ok.post(
        f"/wards/{world.sibling_ward}/periods/{p_dst['id']}/rosters/copy-from-week",
        {
            "expected_version": 0,
            "source_ward_id": str(world.ward),
            "source_period_id": p_src["id"],
        },
    )
    assert r_ok.status_code == 201, r_ok.text
    dst_v1 = spec_ok.get(f"/wards/{world.sibling_ward}/periods/{p_dst['id']}/rosters/1").json()
    assert dst_v1["cells"]["S01"][0] == "A"

    # Cross-tenant source ward -> 403 WARD_FORBIDDEN
    assert_problem(
        spec_ok.post(
            f"/wards/{world.sibling_ward}/periods/{p_dst['id']}/rosters/copy-from-week",
            {
                "expected_version": 1,
                "source_ward_id": str(world.foreign_ward),
                "source_period_id": p_src["id"],
            },
        ),
        403,
        "WARD_FORBIDDEN",
    )


def test_s05_ac09_no_unauthorized_save_rule_set_calls() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "nsched_api"
    for rel in (
        "domain/batch_ops.py",
        "domain/monthly.py",
        "domain/dashboard.py",
        "routes/dashboard.py",
        "routes/rosters.py",
    ):
        p = root / rel
        if p.exists():
            assert "save_rule_set(" not in p.read_text(encoding="utf-8"), rel
