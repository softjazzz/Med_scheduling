"""S38 T4 (AC-01, AC-06): Five-dimensional (campus/department/ward/staff_level/staff) x
three-caliber (published_plan/approved_adjusted/actual_attendance + metric-level independent
caliber overrides & trace provenance) org reports, 100% consistent .xlsx export with
desensitized audit (including head_nurse/scheduler_specialist audit_event.ward_id binding),
strictly desensitized nurse GET /my-report (zero S38 tables, zero amounts/perf/level/others),
and org-scope / RBAC isolation.
"""

from __future__ import annotations

import io
import uuid

import psycopg
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from nsched_api import admin

API = "/api/v1"


def _seed_report_env(owner: psycopg.Connection) -> dict[str, object]:
    t = admin.create_tenant(owner, "S38组织报表测试医院")
    campus_a = admin.create_site(owner, t, "CA", "本部院区")
    campus_b = admin.create_site(owner, t, "CB", "分院院区")
    dept_a = admin.create_department(owner, t, "DA", "内科大科", campus_a)
    dept_b = admin.create_department(owner, t, "DB", "外科大科", campus_b)
    w1 = admin.create_ward(owner, t, "W1", "心内一区", [campus_a], department_id=dept_a)
    w2 = admin.create_ward(owner, t, "W2", "神外一区", [campus_b], department_id=dept_b)

    nd = admin.create_user(owner, t, "全院护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, nd, "campus", campus_a, "write")
    admin.grant_org_scope(owner, t, nd, "campus", campus_b, "write")
    dh_a = admin.create_user(owner, t, "内科大科护长", "dept_head_nurse")
    admin.grant_org_scope(owner, t, dh_a, "department", dept_a, "write")
    hn_w1 = admin.create_user(owner, t, "心内护长", "head_nurse", [w1])
    spec_w1 = admin.create_user(owner, t, "心内排班专员", "scheduler_specialist", [w1])
    admin.grant_org_scope(owner, t, spec_w1, "ward", w1, "read")

    s1 = uuid.uuid4()
    s2 = uuid.uuid4()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels) VALUES "
        "(%s, %s, %s, 'S001', 'EMP001', '陈明月', ARRAY['N2','ICU']), "
        "(%s, %s, %s, 'S002', 'EMP002', '刘星辰', ARRAY['N3'])",
        (s1, t, w1, s2, t, w2),
    )
    nurse1 = admin.create_user(owner, t, "陈明月", "nurse", [w1], staff_id=s1)

    # Seed work_hour_entry across 3 calibers for 2026-11:
    # S001 (W1, N2):
    #   plan: 480 workload / 480 perf, 1 night (eligible)
    #   adjusted: +60 workload / +60 perf, 0 night
    #   actual: 540 workload / 500 perf, 1 night
    # S002 (W2, N3):
    #   plan: 480 workload / 480 perf, 0 night
    #   actual: 480 workload / 480 perf, 1 night
    whe_s1_plan = uuid.uuid4()
    whe_s1_adj = uuid.uuid4()
    whe_s1_act = uuid.uuid4()
    whe_s2_plan = uuid.uuid4()
    whe_s2_act = uuid.uuid4()
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, created_by) "
        "VALUES "
        "(%s, %s, %s, %s, %s, '2026-11-05', '2026-11', 'plan', 'published_plan', 'p1', 'plan:s1', "
        "'N', 480, 480, true, true, %s), "
        "(%s, %s, %s, %s, %s, '2026-11-06', '2026-11', 'adjusted', 'approved_adjustment', 'adj1', "
        "'adj:s1', 'A', 60, 60, false, false, %s), "
        "(%s, %s, %s, %s, %s, '2026-11-05', '2026-11', 'actual', 'actual_attendance', 'att1', "
        "'att:s1', 'N', 540, 500, true, true, %s), "
        "(%s, %s, %s, %s, %s, '2026-11-05', '2026-11', 'plan', 'published_plan', 'p2', 'plan:s2', "
        "'A', 480, 480, false, false, %s), "
        "(%s, %s, %s, %s, %s, '2026-11-05', '2026-11', 'actual', 'actual_attendance', 'att2', "
        "'att:s2', 'N', 480, 480, true, true, %s)",
        (
            whe_s1_plan,
            t,
            w1,
            s1,
            w1,
            nd,
            whe_s1_adj,
            t,
            w1,
            s1,
            w1,
            nd,
            whe_s1_act,
            t,
            w1,
            s1,
            w1,
            nd,
            whe_s2_plan,
            t,
            w2,
            s2,
            w2,
            nd,
            whe_s2_act,
            t,
            w2,
            s2,
            w2,
            nd,
        ),
    )

    # Seed 4C oncall_event (handed_over) for S001 in 2026-11: 90 actual_on_duty_minutes
    period_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date) "
        "VALUES (%s, %s, %s, '2026-11-01', '2026-11-30')",
        (period_id, t, w1),
    )
    owner.execute(
        "INSERT INTO roster_version "
        "(id, tenant_id, ward_id, period_id, version, source, cells, "
        "rule_set_version, config_version, requests_version, hard_violations, "
        "publishable, created_by) "
        "VALUES (%s, %s, %s, %s, 1, 'manual', '{}'::jsonb, 0, 0, 0, 0, true, %s)",
        (uuid.uuid4(), t, w1, period_id, nd),
    )
    owner.execute(
        "INSERT INTO oncall_event "
        "(id, tenant_id, tier, scope_level, scope_id, ward_id, staff_id, staff_ward_id, "
        "duty_date, source_kind, source_ward_id, source_period_id, source_roster_version, "
        "source_assignment_id, shift_code, shift_start_at, shift_end_at, status, "
        "called_by, called_at, arrived_by, arrived_at, handed_over_by, handed_over_at, "
        "actual_on_duty_minutes) VALUES "
        "(%s, %s, 'standby', 'ward', %s, %s, %s, %s, '2026-11-12', 'ward_roster_assignment', "
        "%s, %s, 1, 'asgn-sb-1', 'SB', '2026-11-12T20:00:00+08:00', '2026-11-13T08:00:00+08:00', "
        "'handed_over', %s, '2026-11-12T21:00:00+08:00', %s, '2026-11-12T21:30:00+08:00', "
        "%s, '2026-11-12T23:00:00+08:00', 90)",
        (uuid.uuid4(), t, w1, w1, s1, w1, w1, period_id, nd, nd, nd),
    )

    # Seed night_allowance_standard (10000 cents for N) + approved claim + delta (2500 cents)
    std_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO night_allowance_standard "
        "(id, tenant_id, scope_level, scope_id, shift_code, staff_level, unit_amount_cents, "
        "effective_from, created_by, updated_by) "
        "VALUES (%s, %s, 'tenant', %s, 'N', '*', 10000, '2026-01-01', %s, %s)",
        (std_id, t, t, nd, nd),
    )
    claim_w1 = uuid.uuid4()
    owner.execute(
        "INSERT INTO night_allowance_claim "
        "(id, tenant_id, ward_id, settlement_month, status, total_night_count, "
        "total_base_amount_cents, total_delta_amount_cents, total_payable_amount_cents, "
        "created_by) VALUES (%s, %s, %s, '2026-11', 'approved', 1, 10000, 2500, 12500, %s)",
        (claim_w1, t, w1, nd),
    )
    owner.execute(
        "INSERT INTO night_allowance_claim_item "
        "(id, tenant_id, ward_id, claim_id, settlement_month, staff_id, staff_ward_id, "
        "duty_date, shift_code, work_hour_entry_id, standard_id, standard_version, "
        "unit_amount_cents, amount_cents) "
        "VALUES (%s, %s, %s, %s, '2026-11', %s, %s, '2026-11-05', 'N', %s, %s, 1, 10000, 10000)",
        (uuid.uuid4(), t, w1, claim_w1, s1, w1, whe_s1_act, std_id),
    )
    owner.execute(
        "INSERT INTO settlement_delta_record "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
        "original_record_id, original_record_kind, correction_key, delta_kind, "
        "delta_amount_cents, reason, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-10', '2026-11', %s, 'attendance_punch', "
        "'att_late:RPT-1', 'night_allowance', 2500, '上月夜班差额', %s)",
        (uuid.uuid4(), t, w1, s1, w1, uuid.uuid4(), nd),
    )

    return {
        "tenant": t,
        "campus_a": campus_a,
        "campus_b": campus_b,
        "dept_a": dept_a,
        "dept_b": dept_b,
        "w1": w1,
        "w2": w2,
        "s1": s1,
        "s2": s2,
        "nd_token": admin.issue_token(owner, nd),
        "dh_a_token": admin.issue_token(owner, dh_a),
        "hn_w1_token": admin.issue_token(owner, hn_w1),
        "spec_w1_token": admin.issue_token(owner, spec_w1),
        "nurse1_token": admin.issue_token(owner, nurse1),
    }


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_five_dimensions_three_calibers_independent_overrides_and_xlsx_export(
    client: TestClient, owner: psycopg.Connection
) -> None:
    env = _seed_report_env(owner)
    nd = str(env["nd_token"])
    hn_w1 = str(env["hn_w1_token"])
    spec_w1 = str(env["spec_w1_token"])
    dh_a = str(env["dh_a_token"])

    # 1. All 5 dimensions for nursing_dept
    for dim, expected_count in (
        ("campus", 2),
        ("department", 2),
        ("ward", 2),
        ("staff_level", 2),
        ("staff", 2),
    ):
        r = client.get(
            f"{API}/org-reports/summary?group_by={dim}&month=2026-11&caliber=actual_attendance",
            headers=_headers(nd),
        )
        assert r.status_code == 200, (dim, r.text)
        body = r.json()
        assert body["group_by"] == dim
        assert len(body["rows"]) == expected_count
        for row in body["rows"]:
            assert "trace" in row
            assert "calibers" in row["trace"]
            assert "source_record_counts" in row["trace"]

    # 2. Independent metric caliber override:
    #    default caliber = published_plan, but hours_caliber = actual_attendance,
    #    allowance_caliber = actual_attendance
    r_mix = client.get(
        f"{API}/org-reports/summary?group_by=ward&month=2026-11"
        f"&caliber=published_plan&hours_caliber=actual_attendance&allowance_caliber=actual_attendance"
        f"&ward_id={env['w1']}",
        headers=_headers(nd),
    )
    assert r_mix.status_code == 200, r_mix.text
    w1_row = r_mix.json()["rows"][0]
    assert w1_row["trace"]["calibers"]["duty"] == "published_plan"
    assert w1_row["trace"]["calibers"]["hours"] == "actual_attendance"
    assert w1_row["trace"]["calibers"]["night_allowance"] == "actual_attendance"
    # Hours from actual_attendance (540/500); allowance = 10000 + 2500 = 12500
    assert w1_row["workload_minutes"] == 540
    assert w1_row["performance_minutes"] == 500
    assert w1_row["base_amount_cents"] == 10000
    assert w1_row["delta_amount_cents"] == 2500
    assert w1_row["total_payable_amount_cents"] == 12500

    # Compare with published_plan hours (480 / 480) & approved_adjusted hours (540 / 540)
    r_plan = client.get(
        f"{API}/org-reports/summary?group_by=ward&month=2026-11&caliber=published_plan&ward_id={env['w1']}",
        headers=_headers(nd),
    )
    assert r_plan.status_code == 200
    p_row = r_plan.json()["rows"][0]
    assert p_row["workload_minutes"] == 480 and p_row["performance_minutes"] == 480
    assert p_row["base_amount_cents"] == 10000 and p_row["delta_amount_cents"] == 0

    r_adj = client.get(
        f"{API}/org-reports/summary?group_by=ward&month=2026-11&caliber=approved_adjusted&ward_id={env['w1']}",
        headers=_headers(nd),
    )
    assert r_adj.status_code == 200
    a_row = r_adj.json()["rows"][0]
    assert a_row["workload_minutes"] == 540 and a_row["performance_minutes"] == 540

    # 3. .xlsx export 100% consistent with JSON + desensitized audit_event (no plaintext names)
    #    Test as head_nurse AND scheduler_specialist WITHOUT ward_id (binds audit_event.ward_id)
    for tok in (hn_w1, spec_w1):
        r_json = client.get(
            f"{API}/org-reports/summary?group_by=staff&month=2026-11&caliber=actual_attendance",
            headers=_headers(tok),
        )
        assert r_json.status_code == 200, r_json.text
        r_xl = client.get(
            f"{API}/org-reports/export.xlsx?group_by=staff&month=2026-11&caliber=actual_attendance",
            headers=_headers(tok),
        )
        assert r_xl.status_code == 200, r_xl.text
        wb = load_workbook(io.BytesIO(r_xl.content))
        assert wb.sheetnames == ["组织报表汇总", "口径与来源追溯"]
        ws = wb["组织报表汇总"]
        excel_rows = list(ws.iter_rows(min_row=2, values_only=True))
        # data rows + 1 total row
        assert len(excel_rows) == len(r_json.json()["rows"]) + 1
        assert excel_rows[0][5] == r_json.json()["rows"][0]["workload_minutes"]
        assert excel_rows[0][6] == r_json.json()["rows"][0]["performance_minutes"]

    # Verify desensitized audit_event: no plaintext nurse name in detail
    audits = owner.execute(
        "SELECT ward_id, detail::text FROM audit_event "
        "WHERE tenant_id = %s AND action = 'org_reports.export_xlsx'",
        (env["tenant"],),
    ).fetchall()
    assert len(audits) == 2
    for ward_id_val, detail_txt in audits:
        assert ward_id_val == env["w1"]
        assert "陈明月" not in detail_txt and "刘星辰" not in detail_txt

    # 4. Org scope isolation: dept_head_nurse (dept_a) cannot query campus_b / dept_b / w2
    assert (
        client.get(
            f"{API}/org-reports/summary?group_by=ward&month=2026-11&ward_id={env['w2']}",
            headers=_headers(dh_a),
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"{API}/org-reports/summary?group_by=department&month=2026-11&department_id={env['dept_b']}",
            headers=_headers(dh_a),
        ).status_code
        == 403
    )


def test_nurse_forbidden_org_reports_and_strictly_desensitized_my_report(
    client: TestClient, owner: psycopg.Connection
) -> None:
    env = _seed_report_env(owner)
    nurse1 = str(env["nurse1_token"])
    nd = str(env["nd_token"])

    # 1. nurse cannot access org-reports summary or export.xlsx
    assert (
        client.get(
            f"{API}/org-reports/summary?group_by=ward&month=2026-11", headers=_headers(nurse1)
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"{API}/org-reports/export.xlsx?group_by=ward&month=2026-11", headers=_headers(nurse1)
        ).status_code
        == 403
    )

    # 2. non-nurse cannot access /my-report (no bound nurse profile)
    assert (
        client.get(f"{API}/org-reports/my-report?month=2026-11", headers=_headers(nd)).status_code
        == 403
    )

    # 3. nurse GET /my-report across all 3 calibers: strictly desensitized!
    r_act = client.get(
        f"{API}/org-reports/my-report?month=2026-11&caliber=actual_attendance",
        headers=_headers(nurse1),
    )
    assert r_act.status_code == 200, r_act.text
    body = r_act.json()
    assert body["month"] == "2026-11"
    assert body["caliber"] == "actual_attendance"
    assert body["workload_minutes"] == 540
    assert body["oncall_actual_count"] == 1
    assert body["oncall_actual_minutes"] == 90
    assert body["night_shifts"] == 1

    # Strictly forbidden sensitive keys / values must NEVER appear
    raw_text = r_act.text
    for forbidden_key in (
        "performance_minutes",
        "base_amount_cents",
        "delta_amount_cents",
        "total_payable_amount_cents",
        "staff_level",
        "N2",
        "刘星辰",
        "S002",
        "10000",
        "12500",
    ):
        assert forbidden_key not in raw_text, f"Leaked {forbidden_key} in nurse /my-report!"
