"""Codex Round-2 Remediation — R2-C (Nurse is_head masking, legacy Excel formula safety,
and unsatisfied preference cell explanations).
"""

from __future__ import annotations

import io
import uuid
from datetime import date

import openpyxl
import psycopg
from conftest import Api, World
from fastapi import FastAPI
from wardkit import OFF, A, N, make_period, small_ward

from nsched_api import admin
from nsched_api.domain.statistics import export_statistics
from nsched_api.domain.workbench import export_workbook
from nsched_api.worker import Worker


def test_r2c_nurse_version_list_and_detail_mask_is_head_after_post_publish_draft(
    owner: psycopg.Connection,
    client,
) -> None:
    """R2-C Item 6 (P2-02): After publishing v1 and saving draft v2, nurse version list
    returns ONLY v1 with is_head=True so nurses cannot infer post-publish draft edits.
    """
    t = admin.create_tenant(owner, "R2C版本头掩码医院")
    site = admin.create_site(owner, t, "MAIN", "本部")
    ward = admin.create_ward(owner, t, "W1", "内一病区", [site])
    head_uid = admin.create_user(owner, t, "护长", "head_nurse", [ward])
    nurse_uid = admin.create_user(owner, t, "护士", "nurse", [ward])
    head_api = Api(client, admin.issue_token(owner, head_uid))
    nurse_api = Api(client, admin.issue_token(owner, nurse_uid))

    for s in (A, N, OFF):
        assert head_api.post(f"/wards/{ward}/shift-types", json=s).status_code == 201
    st_r = head_api.post(
        f"/wards/{ward}/staff",
        json={"code": "S001", "employee_no": "E101", "name": "张敏"},
    )
    assert st_r.status_code == 201
    owner.execute(
        "UPDATE app_user SET staff_id = %s WHERE id = %s",
        (uuid.UUID(st_r.json()["id"]), nurse_uid),
    )

    p = head_api.post(
        f"/wards/{ward}/periods",
        json={"start_date": "2026-12-07", "end_date": "2026-12-13", "holidays": []},
    ).json()
    pid = p["id"]

    c_a, c_n, c_off = A["code"], N["code"], OFF["code"]
    cells_v1 = {"S001": [c_a, c_a, c_a, c_a, c_a, c_off, c_off]}
    r1 = head_api.post(
        f"/wards/{ward}/periods/{pid}/rosters",
        json={"expected_version": 0, "cells": cells_v1, "locks": []},
    )
    assert r1.status_code == 201, r1.text

    # Publish v1
    pub = head_api.post(
        f"/wards/{ward}/periods/{pid}/publish",
        json={"expected_version": 1, "note": "正式发布v1"},
    )
    assert pub.status_code == 200, pub.text

    # Head nurse saves post-publish draft v2
    cells_v2 = {"S001": [c_a, c_a, c_n, c_off, c_a, c_off, c_off]}
    r2 = head_api.post(
        f"/wards/{ward}/periods/{pid}/rosters",
        json={
            "expected_version": 1,
            "cells": cells_v2,
            "locks": [],
            "unlock_reason": "发布后护长微调草稿v2",
        },
    )
    assert r2.status_code == 201, r2.text

    # Head nurse sees both v2 (is_head=True) and v1 (is_head=False)
    head_versions = head_api.get(f"/wards/{ward}/periods/{pid}/rosters").json()
    by_ver = {v["version"]: v for v in head_versions}
    assert set(by_ver) == {1, 2}
    assert by_ver[2]["is_head"] is True
    assert by_ver[1]["is_head"] is False

    # Nurse MUST see ONLY v1, with is_head=True and published=True (no draft-head leak)
    nurse_versions = nurse_api.get(f"/wards/{ward}/periods/{pid}/rosters").json()
    assert len(nurse_versions) == 1
    assert nurse_versions[0]["version"] == 1
    assert nurse_versions[0]["published"] is True
    assert nurse_versions[0]["is_head"] is True
    assert "note" not in nurse_versions[0]

    # Nurse detail endpoint for v1 also reports is_head=True; v2 remains 403
    nurse_v1 = nurse_api.get(f"/wards/{ward}/periods/{pid}/rosters/1")
    assert nurse_v1.status_code == 200
    assert nurse_v1.json()["is_head"] is True
    nurse_v2 = nurse_api.get(f"/wards/{ward}/periods/{pid}/rosters/2")
    assert nurse_v2.status_code == 403


def test_r2c_weekly_workbench_export_workbook_blocks_formula_injection() -> None:
    """R2-C Item 7 (P2-04): Weekly roster export_workbook escapes formula-triggering text
    and writes explicit string data_type='s'.
    """
    dates = [date(2026, 12, 7), date(2026, 12, 8)]
    payloads = {
        "S001": "=SUM(A1:A2)",
        "S002": "+cmd|' /C calc'!A0",
        "S003": "-2+3",
        "S004": "@SUM(1,2)",
        "S005": "\t=1+1",
        "S006": "\r+2+2",
    }
    raw = export_workbook(
        ward_name="=WARD_INJECT",
        dates=dates,
        cells={code: ["A", "=SHIFT"] for code in payloads},
        names=payloads,
        shift_colors={"A": "#E6F4FF"},
        holidays=set(),
        draft=False,
        hard_violations=0,
    )
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=False)
    ws = wb.active
    assert ws is not None

    title_cell = ws["A1"]
    assert title_cell.data_type == "s"
    assert isinstance(title_cell.value, str) and title_cell.value.startswith("'=WARD_INJECT")

    by_code = {}
    for row_idx in range(3, ws.max_row + 1):
        name_cell = ws.cell(row=row_idx, column=1)
        code_cell = ws.cell(row=row_idx, column=2)
        shift_cell = ws.cell(row=row_idx, column=4)
        assert name_cell.data_type == "s"
        assert code_cell.data_type == "s"
        assert shift_cell.data_type == "s"
        by_code[code_cell.value] = (name_cell.value, shift_cell.value)

    for code, dangerous in payloads.items():
        saved_name, saved_shift = by_code[code]
        # OpenXML normalizes bare CR (\r) to LF (\n) inside string cells
        expected = "'" + dangerous.replace("\r", "\n")
        assert saved_name == expected
        assert saved_shift == "'=SHIFT"


def test_r2c_legacy_statistics_export_blocks_formula_injection() -> None:
    """R2-C Item 7 (P2-04): Legacy statistics export_statistics escapes dangerous strings
    across both summary and period-detail sheets while keeping numeric cells numeric.
    """
    stats = {
        "from": "2026-12-07",
        "to": "2026-12-13",
        "note": "统计测试",
        "periods": [
            {
                "start_date": "2026-12-07",
                "end_date": "2026-12-13",
                "roster_version": 1,
                "staff": {
                    "S001": {
                        "paid_minutes": 2400,
                        "scheduled_minutes": 2400,
                        "work_days": 5,
                        "rest_days": 2,
                        "nights": 1,
                        "weekends": 1,
                        "holidays": 0,
                        "shift_counts": {"A": 4, "N": 1},
                    },
                    "S002": {
                        "paid_minutes": 1920,
                        "scheduled_minutes": 1920,
                        "work_days": 4,
                        "rest_days": 3,
                        "nights": 0,
                        "weekends": 0,
                        "holidays": 0,
                        "shift_counts": {"A": 4},
                    },
                },
            }
        ],
        "staff": {
            "S001": {
                "paid_minutes": 2400,
                "scheduled_minutes": 2400,
                "work_days": 5,
                "rest_days": 2,
                "nights": 1,
                "weekends": 1,
                "holidays": 0,
                "shift_counts": {"A": 4, "N": 1},
            },
            "S002": {
                "paid_minutes": 1920,
                "scheduled_minutes": 1920,
                "work_days": 4,
                "rest_days": 3,
                "nights": 0,
                "weekends": 0,
                "holidays": 0,
                "shift_counts": {"A": 4},
            },
        },
        "ledgers": {"=LEDGER_KEY": {"S001": 2, "S002": 1}},
    }
    names = {"S001": "=SUM(A1:A2)", "S002": "+cmd|' /C calc'!A0"}
    raw = export_statistics(stats, names, "=WARD_STAT")
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=False)

    summary = wb["汇总"]
    assert summary["A1"].data_type == "s"
    assert isinstance(summary["A1"].value, str) and summary["A1"].value.startswith("'=WARD_STAT")

    # Summary rows
    s1_name = summary.cell(row=3, column=1)
    s1_hours = summary.cell(row=3, column=3)
    s2_name = summary.cell(row=4, column=1)
    assert s1_name.data_type == "s" and s1_name.value == "'=SUM(A1:A2)"
    assert s2_name.data_type == "s" and s2_name.value == "'+cmd|' /C calc'!A0"
    assert s1_hours.data_type == "n" and s1_hours.value == 40

    # Detail sheet
    detail = wb["各周期"]
    d1_name = detail.cell(row=2, column=4)
    d2_name = detail.cell(row=3, column=4)
    d1_hours = detail.cell(row=2, column=6)
    assert d1_name.data_type == "s" and d1_name.value == "'=SUM(A1:A2)"
    assert d2_name.data_type == "s" and d2_name.value == "'+cmd|' /C calc'!A0"
    assert d1_hours.data_type == "n" and d1_hours.value == 40


def test_r2c_http_weekly_and_statistics_xlsx_exports_escape_formula_names(
    owner: psycopg.Connection,
    client,
) -> None:
    """R2-C Item 7 (P2-04): End-to-end HTTP .xlsx exports for weekly roster & statistics
    neutralize formula-like staff names in downloaded workbooks.
    """
    t = admin.create_tenant(owner, "R2C导出安全医院")
    site = admin.create_site(owner, t, "MAIN", "本部")
    ward = admin.create_ward(owner, t, "W1", "+病区一", [site])
    head_uid = admin.create_user(owner, t, "护长", "head_nurse", [ward])
    head_api = Api(client, admin.issue_token(owner, head_uid))

    for s in (A, N, OFF):
        assert head_api.post(f"/wards/{ward}/shift-types", json=s).status_code == 201
    assert (
        head_api.post(
            f"/wards/{ward}/staff",
            json={"code": "S001", "employee_no": "E201", "name": "=SUM(A1:A2)"},
        ).status_code
        == 201
    )
    assert (
        head_api.post(
            f"/wards/{ward}/staff",
            json={"code": "S002", "employee_no": "E202", "name": "+cmd"},
        ).status_code
        == 201
    )

    p = head_api.post(
        f"/wards/{ward}/periods",
        json={"start_date": "2026-12-07", "end_date": "2026-12-13", "holidays": []},
    ).json()
    pid = p["id"]
    c_a, c_off = A["code"], OFF["code"]
    assert (
        head_api.post(
            f"/wards/{ward}/periods/{pid}/rosters",
            json={
                "expected_version": 0,
                "cells": {
                    "S001": [c_a, c_a, c_a, c_a, c_a, c_off, c_off],
                    "S002": [c_a, c_a, c_a, c_a, c_a, c_off, c_off],
                },
                "locks": [],
            },
        ).status_code
        == 201
    )

    weekly_resp = head_api.get(f"/wards/{ward}/periods/{pid}/rosters/1/export.xlsx")
    assert weekly_resp.status_code == 200
    wb_weekly = openpyxl.load_workbook(io.BytesIO(weekly_resp.content), data_only=False)
    ws_weekly = wb_weekly.active
    assert ws_weekly is not None
    assert ws_weekly["A1"].data_type == "s" and str(ws_weekly["A1"].value).startswith("'+病区一")
    assert ws_weekly.cell(row=3, column=1).data_type == "s"
    assert ws_weekly.cell(row=3, column=1).value == "'=SUM(A1:A2)"
    assert ws_weekly.cell(row=4, column=1).data_type == "s"
    assert ws_weekly.cell(row=4, column=1).value == "'+cmd"

    stat_resp = head_api.get(
        f"/wards/{ward}/statistics.xlsx",
        params={"from": "2026-12-07", "to": "2026-12-13"},
    )
    assert stat_resp.status_code == 200
    wb_stat = openpyxl.load_workbook(io.BytesIO(stat_resp.content), data_only=False)
    ws_sum = wb_stat["汇总"]
    ws_det = wb_stat["各周期"]
    assert ws_sum["A1"].data_type == "s" and str(ws_sum["A1"].value).startswith("'+病区一")
    assert ws_sum.cell(row=3, column=1).data_type == "s"
    assert ws_sum.cell(row=3, column=1).value == "'=SUM(A1:A2)"
    assert ws_sum.cell(row=4, column=1).value == "'+cmd"
    assert ws_det.cell(row=2, column=4).data_type == "s"
    assert ws_det.cell(row=2, column=4).value == "'=SUM(A1:A2)"
    assert ws_det.cell(row=3, column=4).value == "'+cmd"


def test_r2c_explain_reports_concrete_unmet_preference_reason(
    app: FastAPI,
    head: Api,
    world: World,
) -> None:
    """R2-C Item 8 (P2-02): Cell explain endpoint surfaces concrete unsatisfied preference
    explanation when a nurse's wish could not be honored due to shift coverage.
    """
    ward = small_ward(head, world)
    period = make_period(ward)
    target_day = period["start_date"]
    # Every active staff avoids work on target_day -> hard coverage forces several to work
    for member in ward.staff:
        r = head.post(
            f"{ward.base}/periods/{period['id']}/requests",
            {
                "staff_id": member["id"],
                "kind": "wish",
                "start_date": target_day,
                "end_date": target_day,
                "wish_mode": "avoid",
                "wish_target": "work",
            },
        )
        assert r.status_code == 201, r.text

    job = head.post(f"{ward.base}/periods/{period['id']}/solve-jobs", {}).json()
    Worker(app.state.db).run_once()
    result = head.get(f"{ward.base}/solve-jobs/{job['id']}").json()["result"]
    assert result["roster_version"] == 1
    roster = head.get(f"{ward.base}/periods/{period['id']}/rosters/1").json()

    day_idx = roster["dates"].index(target_day)
    working_code = next(
        code for code, row in sorted(roster["cells"].items()) if row[day_idx] != "休"
    )

    exp = head.get(
        f"{ward.base}/periods/{period['id']}/rosters/1/explain",
        params={"staff": working_code, "date": target_day},
    )
    assert exp.status_code == 200, exp.text
    body = exp.json()
    assert len(body["reasons"]) <= 3
    pref_reasons = [r for r in body["reasons"] if r["kind"] == "preference"]
    assert pref_reasons, f"expected unmet preference reason, got {body['reasons']}"
    assert "未满足偏好" in pref_reasons[0]["text"]
    assert "不希望上班" in pref_reasons[0]["text"]
