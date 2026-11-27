"""S38 T3 (AC-04, AC-05, AC-06): Performance push/pull export (batch_key idempotency,
incremental delta deduplication, full_snapshot ON CONFLICT DO NOTHING, explicit replay
without new items, .xlsx consistency) & Excel temporary supplement (templates, dry-run
preview with row errors & settled-month delta hint, PC-only idempotent commit).
"""

from __future__ import annotations

import io
import uuid

import psycopg
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from nsched_api import admin

API = "/api/v1"


def _seed_env(owner: psycopg.Connection) -> dict[str, object]:
    t = admin.create_tenant(owner, "S38绩效与补录测试医院")
    campus = admin.create_site(owner, t, "C1", "中心院区")
    dept = admin.create_department(owner, t, "D1", "内科大科", campus)
    w1 = admin.create_ward(owner, t, "W1", "心内一区", [campus], department_id=dept)
    w2 = admin.create_ward(owner, t, "W2", "呼吸一区", [campus], department_id=dept)

    nd = admin.create_user(owner, t, "护理部管理员", "nursing_dept")
    admin.grant_org_scope(owner, t, nd, "campus", campus, "write")
    dh = admin.create_user(owner, t, "大科护士长", "dept_head_nurse")
    admin.grant_org_scope(owner, t, dh, "department", dept, "write")
    hn = admin.create_user(owner, t, "心内护长", "head_nurse", [w1])
    spec = admin.create_user(owner, t, "排班专员", "scheduler_specialist", [w1])

    s1 = uuid.uuid4()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels) "
        "VALUES (%s, %s, %s, 'S001', 'EMP001', '张敏', ARRAY['N2'])",
        (s1, t, w1),
    )
    nurse = admin.create_user(owner, t, "张敏", "nurse", [w1], staff_id=s1)

    # Seed actual work_hour_entry in 2026-11
    whe1 = uuid.uuid4()
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-11-10', '2026-11', 'actual', 'actual_attendance', "
        "'P-INIT-1', 'att:P-INIT-1', 'N', 480, 480, true, true, %s)",
        (whe1, t, w1, s1, w1, nd),
    )

    # Seed standard & approved night allowance claim for 2026-11 + settled claim for 2026-10
    std_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO night_allowance_standard "
        "(id, tenant_id, scope_level, scope_id, shift_code, staff_level, unit_amount_cents, "
        "effective_from, created_by, updated_by) "
        "VALUES (%s, %s, 'tenant', %s, 'N', '*', 12000, '2026-01-01', %s, %s)",
        (std_id, t, t, nd, nd),
    )
    claim_nov = uuid.uuid4()
    owner.execute(
        "INSERT INTO night_allowance_claim "
        "(id, tenant_id, ward_id, settlement_month, status, total_night_count, "
        "total_base_amount_cents, total_delta_amount_cents, total_payable_amount_cents, "
        "created_by) VALUES (%s, %s, %s, '2026-11', 'approved', 1, 12000, 0, 12000, %s)",
        (claim_nov, t, w1, nd),
    )
    owner.execute(
        "INSERT INTO night_allowance_claim_item "
        "(id, tenant_id, ward_id, claim_id, settlement_month, staff_id, staff_ward_id, "
        "duty_date, shift_code, work_hour_entry_id, standard_id, standard_version, "
        "unit_amount_cents, amount_cents) "
        "VALUES (%s, %s, %s, %s, '2026-11', %s, %s, '2026-11-10', 'N', %s, %s, 1, 12000, 12000)",
        (uuid.uuid4(), t, w1, claim_nov, s1, w1, whe1, std_id),
    )
    owner.execute(
        "INSERT INTO night_allowance_claim "
        "(id, tenant_id, ward_id, settlement_month, status, settled_by, settled_at, created_by) "
        "VALUES (%s, %s, %s, '2026-10', 'settled', %s, now(), %s)",
        (uuid.uuid4(), t, w1, nd, nd),
    )

    return {
        "tenant": t,
        "campus": campus,
        "dept": dept,
        "w1": w1,
        "w2": w2,
        "s1": s1,
        "nd": nd,
        "nd_token": admin.issue_token(owner, nd),
        "dh_token": admin.issue_token(owner, dh),
        "hn_token": admin.issue_token(owner, hn),
        "spec_token": admin.issue_token(owner, spec),
        "nurse_token": admin.issue_token(owner, nurse),
    }


def _headers(token: str, *, key: str | None = None, channel: str | None = None) -> dict[str, str]:
    h = {"Authorization": f"Bearer {token}"}
    if key:
        h["Idempotency-Key"] = key
    if channel:
        h["X-Client-Channel"] = channel
    return h


def _make_xlsx(headers: list[str], rows: list[list[object]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_performance_push_incremental_delta_replay_and_xlsx_export(
    client: TestClient, owner: psycopg.Connection
) -> None:
    env = _seed_env(owner)
    nd = str(env["nd_token"])
    hn = str(env["hn_token"])
    t, w1, s1, nd_uid = env["tenant"], env["w1"], env["s1"], env["nd"]

    push_req = {
        "batch_key": "perf-2026-11-01",
        "settlement_month": "2026-11",
        "scope_level": "ward",
        "scope_id": str(w1),
        "caliber": "actual_attendance",
        "push_mode": "incremental_delta",
    }

    # 1. RBAC & PC-only guard
    assert (
        client.post(
            f"{API}/integrations/performance/push", json=push_req, headers=_headers(hn)
        ).status_code
        == 403
    )
    r_mob = client.post(
        f"{API}/integrations/performance/push",
        json=push_req,
        headers=_headers(nd, channel="miniprogram"),
    )
    assert r_mob.status_code == 403 and r_mob.json()["code"] == "PUBLISH_PC_ONLY"

    # 2. First incremental push -> pushes work_hours + night_allowance_item + roster_summary
    r1 = client.post(f"{API}/integrations/performance/push", json=push_req, headers=_headers(nd))
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["deduplicated"] is False
    assert b1["contract_mode"] == "synthetic_contract"
    assert b1["status"] == "pushed"
    assert b1["item_count"] >= 2
    assert b1["total_workload_minutes"] == 480
    assert b1["total_allowance_cents"] == 12000

    # 3. Same batch_key + same params -> 200 deduplicated=True; different params -> 409
    r1_dup = client.post(
        f"{API}/integrations/performance/push", json=push_req, headers=_headers(nd)
    )
    assert r1_dup.status_code == 200 and r1_dup.json()["deduplicated"] is True
    assert r1_dup.json()["id"] == b1["id"]

    r1_conf = client.post(
        f"{API}/integrations/performance/push",
        json={**push_req, "caliber": "published_plan"},
        headers=_headers(nd),
    )
    assert r1_conf.status_code == 409
    assert r1_conf.json()["code"] == "INTEGRATION_IDEMPOTENCY_CONFLICT"

    # 4. Second incremental push with new batch_key & NO new data -> 0 items (empty_no_delta)!
    r2 = client.post(
        f"{API}/integrations/performance/push",
        json={**push_req, "batch_key": "perf-2026-11-02"},
        headers=_headers(nd),
    )
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert b2["status"] == "empty_no_delta"
    assert b2["item_count"] == 0
    assert b2["skipped_already_pushed_count"] == b1["item_count"]

    # 5. Add new settlement_delta_record targeting 2026-11 -> 3rd push ONLY pushes delta!
    delta_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO settlement_delta_record "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
        "original_record_id, original_record_kind, correction_key, delta_kind, "
        "delta_workload_minutes, delta_performance_minutes, delta_amount_cents, "
        "reason, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-10', '2026-11', %s, 'attendance_punch', "
        "'att_late:P-DELTA-1', 'hours_and_allowance', 240, 240, 6000, '补发差额', %s)",
        (delta_id, t, w1, s1, w1, uuid.uuid4(), nd_uid),
    )
    r3 = client.post(
        f"{API}/integrations/performance/push",
        json={**push_req, "batch_key": "perf-2026-11-03"},
        headers=_headers(nd),
    )
    assert r3.status_code == 200, r3.text
    b3 = r3.json()
    assert b3["status"] == "pushed"
    pushed_kinds = [it["item_kind"] for it in b3["payload"]["items"]]
    assert "settlement_delta" in pushed_kinds
    assert "night_allowance_item" not in pushed_kinds
    assert b3["total_delta_cents"] == 6000

    # 6. full_snapshot mode succeeds with ON CONFLICT DO NOTHING
    r_full = client.post(
        f"{API}/integrations/performance/push",
        json={**push_req, "batch_key": "perf-2026-11-full", "push_mode": "full_snapshot"},
        headers=_headers(nd),
    )
    assert r_full.status_code == 200, r_full.text
    assert r_full.json()["item_count"] >= 3

    # 7. Explicit replay of b1 -> increments replay_count, same sha, NO new item rows
    items_before = owner.execute(
        "SELECT count(*) FROM performance_push_item WHERE tenant_id = %s", (t,)
    ).fetchone()
    r_rep = client.post(
        f"{API}/integrations/performance/batches/{b1['id']}/replay",
        headers=_headers(nd, key="replay-key-01"),
    )
    assert r_rep.status_code == 200, r_rep.text
    rep = r_rep.json()
    assert rep["replay_count"] == 1
    assert rep["payload_sha256"] == b1["payload_sha256"]
    assert rep["status"] == "replayed"
    items_after = owner.execute(
        "SELECT count(*) FROM performance_push_item WHERE tenant_id = %s", (t,)
    ).fetchone()
    assert items_after == items_before

    # 8. .xlsx export matches batch JSON 100%
    r_xlsx = client.get(
        f"{API}/integrations/performance/batches/{b1['id']}/export.xlsx",
        headers=_headers(nd),
    )
    assert r_xlsx.status_code == 200
    wb = load_workbook(io.BytesIO(r_xlsx.content))
    ws = wb.worksheets[0]
    data_rows = list(ws.iter_rows(min_row=2, values_only=True))
    assert len(data_rows) == b1["item_count"]


def test_excel_temp_supplement_templates_preview_and_frozen_commit(
    client: TestClient, owner: psycopg.Connection
) -> None:
    env = _seed_env(owner)
    hn = str(env["hn_token"])
    spec = str(env["spec_token"])
    nurse = str(env["nurse_token"])
    w1, w2 = env["w1"], env["w2"]

    # 1. Template download & RBAC
    assert (
        client.get(
            f"{API}/integrations/excel-supplement/template.xlsx?kind=staff_change",
            headers=_headers(nurse),
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"{API}/integrations/excel-supplement/template.xlsx?kind=staff_change",
            headers=_headers(spec),
        ).status_code
        == 403
    )
    for kind in ("staff_change", "attendance_supplement"):
        rt = client.get(
            f"{API}/integrations/excel-supplement/template.xlsx?kind={kind}",
            headers=_headers(hn),
        )
        assert rt.status_code == 200
        wb = load_workbook(io.BytesIO(rt.content))
        assert len(wb.sheetnames) >= 2

    # 2. Preview with row errors (invalid staff_level N9) -> reports row & column, zero DB writes
    bad_staff_xlsx = _make_xlsx(
        ["工号", "姓名", "代号", "职级", "职称", "手机号"],
        [["EMP001", "张敏", "S001", "N9", "主管护师", "13800138000"]],
    )
    rp_bad = client.post(
        f"{API}/integrations/excel-supplement/preview",
        data={"kind": "staff_change", "ward_id": str(w1)},
        files={
            "file": (
                "bad.xlsx",
                bad_staff_xlsx,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=_headers(hn),
    )
    assert rp_bad.status_code == 200, rp_bad.text
    assert rp_bad.json()["can_commit"] is False
    assert len(rp_bad.json()["errors"]) == 1
    assert rp_bad.json()["errors"][0]["row"] == 2

    # Commit with errors -> 422 VALIDATION_FAILED
    rc_bad = client.post(
        f"{API}/integrations/excel-supplement/commit",
        data={"kind": "staff_change", "ward_id": str(w1), "delivery_id": "xl-bad-1"},
        files={
            "file": (
                "bad.xlsx",
                bad_staff_xlsx,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=_headers(hn),
    )
    assert rc_bad.status_code == 422 and rc_bad.json()["code"] == "VALIDATION_FAILED"

    # 3. Cross-ward scope forbidden for head_nurse (w2 not in write_ward_ids)
    good_att_xlsx = _make_xlsx(
        ["打卡流水号", "工号", "代号", "打卡类型", "班次代码", "上班时间", "下班时间", "设备编号"],
        [
            [
                "XL-FROZEN-001",
                "EMP001",
                "S001",
                "work",
                "A",
                "2026-10-18 08:00:00",
                "2026-10-18 16:00:00",
                "GATE-1",
            ]
        ],
    )
    assert (
        client.post(
            f"{API}/integrations/excel-supplement/preview",
            data={"kind": "attendance_supplement", "ward_id": str(w2)},
            files={
                "file": (
                    "att.xlsx",
                    good_att_xlsx,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            headers=_headers(hn),
        ).status_code
        == 403
    )

    # 4. Preview attendance_supplement hitting frozen 2026-10 -> will_route_to_delta=True!
    rp_ok = client.post(
        f"{API}/integrations/excel-supplement/preview",
        data={"kind": "attendance_supplement", "ward_id": str(w1)},
        files={
            "file": (
                "att.xlsx",
                good_att_xlsx,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=_headers(hn),
    )
    assert rp_ok.status_code == 200, rp_ok.text
    pj = rp_ok.json()
    assert pj["can_commit"] is True
    assert pj["delta_routed_rows"] == 1
    assert pj["preview_rows"][0]["will_route_to_delta"] is True

    # 5. Commit on mobile channel -> 403 PUBLISH_PC_ONLY
    rc_mob = client.post(
        f"{API}/integrations/excel-supplement/commit",
        data={"kind": "attendance_supplement", "ward_id": str(w1), "delivery_id": "xl-att-mob"},
        files={
            "file": (
                "att.xlsx",
                good_att_xlsx,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=_headers(hn, channel="h5"),
    )
    assert rc_mob.status_code == 403 and rc_mob.json()["code"] == "PUBLISH_PC_ONLY"

    # 6. Commit on PC -> succeeds with head_nurse (scope_level='ward'), routes to delta, idempotent!
    rc1 = client.post(
        f"{API}/integrations/excel-supplement/commit",
        data={"kind": "attendance_supplement", "ward_id": str(w1), "delivery_id": "xl-att-001"},
        files={
            "file": (
                "att.xlsx",
                good_att_xlsx,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=_headers(hn),
    )
    assert rc1.status_code == 200, rc1.text
    c1 = rc1.json()
    assert c1["scope_level"] == "ward"
    assert c1["delta_routed_records"] == 1
    assert c1["deduplicated"] is False

    # Idempotent retry
    rc2 = client.post(
        f"{API}/integrations/excel-supplement/commit",
        data={"kind": "attendance_supplement", "ward_id": str(w1), "delivery_id": "xl-att-001"},
        files={
            "file": (
                "att.xlsx",
                good_att_xlsx,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=_headers(hn),
    )
    assert rc2.status_code == 200 and rc2.json()["deduplicated"] is True
