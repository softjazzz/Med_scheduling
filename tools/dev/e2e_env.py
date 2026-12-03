"""Throwaway environment for the browser tests (S08 AC-20).

Starts a private PostgreSQL instance in a temp directory, migrates, seeds the
synthetic demo hospital and writes Excel fixtures. Prints one JSON line with the
connection string and tokens, then waits until stdin closes, stops the instance
and deletes the directory. Synthetic data only.

    uv run --project api python tools/dev/e2e_env.py <out_dir>
"""

from __future__ import annotations

import json
import random
import shutil
import sys
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID

from openpyxl import Workbook
from psycopg.types.json import Jsonb

from nsched_api import admin, cli, migrate
from nsched_api.db import Conn, connect_dicts
from nsched_api.domain.rule_memory import stamp
from nsched_api.domain.rules import RuleEntry
from nsched_api.domain.snapshot import build as build_snapshot
from nsched_api.domain.staff_import import COLUMNS
from nsched_api.domain.templates import TEMPLATES
from nsched_api.ids import uuid7
from nsched_api.jobs import store_input
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster, find_bin_dir, free_port
from nsched_api.routes.shift_types import insert_shift_type
from nsched_api.routes.staff import insert_staff

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "synth"))
from ward import ward as synthetic_ward  # noqa: E402

DBNAME = "nsched_e2e"


def fixtures(out: Path) -> dict[str, str]:
    header = [name for name, _required, _note in COLUMNS]
    files = {
        "import_bad": [
            ["E900", "导入甲", None, "N2", None, "外包", None, None, None, 160],
            [None, "缺工号", None, "N1", None, None, None, None, None, None],
        ],
        "import_good": [
            ["E901", "导入乙", None, "N2", None, "轮转", None, None, None, 160],
            ["E902", "导入丙", None, "N3", None, "轮转", None, None, None, 160],
        ],
    }
    paths = {"history": history_fixture(out)} | grid_fixtures(out)
    for name, rows in files.items():
        wb = Workbook()
        ws = wb.active
        assert ws is not None
        ws.append(header)
        for row in rows:
            ws.append(row)
        path = out / f"{name}.xlsx"
        wb.save(path)
        paths[name] = str(path)
    return paths


def grid_fixtures(out: Path) -> dict[str, str]:
    """Generator-derived staff files, imported by the browser through the public API."""
    paths = {}
    for count, start in ((30, date(2026, 12, 1)), (200, date(2027, 1, 1))):
        payload = synthetic_ward(count, 31, start, seed=7)
        wb = Workbook()
        ws = wb.active
        assert ws is not None
        ws.append([name for name, _required, _note in COLUMNS])
        for member in payload["staff"]:
            ws.append(
                [
                    f"G-{member['id']}",
                    f"合成网格{member['id']}",
                    member["id"],
                    member["labels"][0],
                    None,
                    member["pools"][0],
                    None,
                    member.get("employment_start"),
                    None,
                    160,
                ]
            )
        file = out / f"grid-{count}.xlsx"
        wb.save(file)
        paths[f"grid_{count}"] = str(file)
    config = out / "grid-shifts.json"
    config.write_text(json.dumps(payload["shift_types"], ensure_ascii=False), encoding="utf-8")
    paths["grid_shifts"] = str(config)
    return paths


def history_fixture(out: Path) -> str:
    """Six months of synthetic history for the 30 demo nurses (S04 browser test).

    Random shift blocks (night block = N, 夜下, 休), with two planted patterns:
    合成护士03 never works the day shift on Fridays, and 合成护士05 and 合成护士09
    never work the day shift together. Some day shifts are written "白", some rest
    days are left blank.
    """
    rng = random.Random(11)
    # A historical import must be strictly in the past, not a future plan.
    first = date(2025, 6, 1)
    days = [first + timedelta(days=i) for i in range(183)]
    grid: dict[int, list[str]] = {}
    for n in range(1, 31):
        row: list[str] = []
        while len(row) < len(days):
            r = rng.random()
            row += (
                ["A"]
                if r < 0.45
                else ["P"]
                if r < 0.65
                else ["N", "夜下", "休"]
                if r < 0.77
                else ["休"]
            )
        grid[n] = row[: len(days)]
    for i, d in enumerate(days):
        if d.weekday() == 4 and grid[3][i] == "A":
            grid[3][i] = "P"
        if grid[5][i] == "A" and grid[9][i] == "A":
            grid[9][i] = "P"
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["姓名", "工号", *[d.isoformat() for d in days]])
    for n, row in grid.items():
        values: list[str | None] = []
        for i, code in enumerate(row):
            if n == 1 and code == "A" and i % 9 == 0:
                values.append("白")
            elif code == "休" and i % 13 == 0:
                values.append(None)
            else:
                values.append(code)
        ws.append([f"合成护士{n:02d}", f"D{n:04d}", *values])
    path = out / "history.xlsx"
    wb.save(path)
    return str(path)


def seed_s32_joint(conn: Conn, tenant: UUID) -> dict[str, str]:
    """Isolated 2-ward department for S32 joint-solve & smart drawer browser acceptance."""
    dept_id = admin.create_department(conn, tenant, "DEPT_S32", "大科联合验收（合成）")
    ward_a = admin.create_ward(conn, tenant, "S32A", "联合一区（合成）", department_id=dept_id)
    ward_b = admin.create_ward(conn, tenant, "S32B", "联合二区（合成）", department_id=dept_id)
    dept_head = admin.create_user(conn, tenant, "联合验收科护士长", "dept_head_nurse")
    admin.grant_org_scope(conn, tenant, dept_head, "department", dept_id, "write")
    token = admin.issue_token(conn, dept_head)

    shifts = TEMPLATES["apn"]["shift_types"]
    for wid in (ward_a, ward_b):
        for i, shift in enumerate(shifts):
            insert_shift_type(conn, tenant, wid, {"sort_order": i * 10} | shift)

    staff_a_ids: list[UUID] = []
    for i in range(5):
        row = insert_staff(
            conn,
            tenant,
            ward_a,
            {
                "code": f"A{i + 1:02d}",
                "employee_no": f"S32A{i + 1:03d}",
                "name": f"一区合成护士{i + 1:02d}",
                "labels": ["N2"],
                "pools": ["rotating"],
                "target_minutes": 40 * 60,
            },
        )
        staff_a_ids.append(row["id"])
    for i in range(3):
        insert_staff(
            conn,
            tenant,
            ward_b,
            {
                "code": f"B{i + 1:02d}",
                "employee_no": f"S32B{i + 1:03d}",
                "name": f"二区合成护士{i + 1:02d}",
                "labels": ["N2"],
                "pools": ["rotating"],
                "target_minutes": 40 * 60,
            },
        )

    # Authorize two Ward A nurses to support Ward B
    for sid in staff_a_ids[-2:]:
        conn.execute(
            """
            INSERT INTO staff_support_ward (
                id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (uuid7(), tenant, dept_id, sid, ward_a, ward_b, dept_head),
        )

    def _seed_rules(wid: UUID, a_min: int, p_min: int) -> None:
        raw_rules = [
            {
                "rule": {
                    "id": f"cov-a-{wid.hex[:6]}",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"白班至少 {a_min} 人",
                    "params": {"shifts": {"codes": ["A"]}, "min": a_min},
                },
                "meta": {"source_level": "ward", "reason": "S32 联合验收覆盖底线"},
            },
            {
                "rule": {
                    "id": f"cov-p-{wid.hex[:6]}",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"小夜班至少 {p_min} 人",
                    "params": {"shifts": {"codes": ["P"]}, "min": p_min},
                },
                "meta": {"source_level": "ward", "reason": "S32 联合验收覆盖底线"},
            },
        ]
        entries = [
            e.model_dump(mode="json")
            for e in stamp(
                [RuleEntry.model_validate(r) for r in raw_rules],
                [],
                str(dept_head),
                datetime.now(UTC),
            )
        ]
        conn.execute(
            "INSERT INTO rule_set_version "
            "(tenant_id, ward_id, version, rules, note, created_by, public_note) "
            "VALUES (%s, %s, 1, %s, %s, %s, true)",
            (tenant, wid, Jsonb(entries), "S32 联合验收规则", dept_head),
        )
        conn.execute(
            "UPDATE ward SET rule_set_version = 1, config_version = 1 WHERE id = %s",
            (wid,),
        )

    _seed_rules(ward_a, a_min=1, p_min=1)
    _seed_rules(ward_b, a_min=2, p_min=1)

    period_a = uuid7()
    period_b = uuid7()
    for pid, wid in ((period_a, ward_a), (period_b, ward_b)):
        conn.execute(
            "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date, holidays) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (pid, tenant, wid, date(2027, 3, 1), date(2027, 3, 7), []),
        )

    return {
        "department_id": str(dept_id),
        "ward_a": str(ward_a),
        "ward_b": str(ward_b),
        "period_a": str(period_a),
        "period_b": str(period_b),
        "dept_head_nurse_token": token,
    }


def seed_s33_fortnight(conn: Conn, tenant: UUID) -> dict[str, str]:
    """Isolated 2-ward department with contiguous 7+7 periods for S33 browser acceptance."""
    dept_id = admin.create_department(conn, tenant, "DEPT_S33", "双周验收大科（合成）")
    ward_a = admin.create_ward(conn, tenant, "S33A", "双周一区（合成）", department_id=dept_id)
    ward_b = admin.create_ward(conn, tenant, "S33B", "双周二区（合成）", department_id=dept_id)
    dept_head = admin.create_user(conn, tenant, "双周验收科护士长", "dept_head_nurse")
    admin.grant_org_scope(conn, tenant, dept_head, "department", dept_id, "write")
    dept_token = admin.issue_token(conn, dept_head)

    shifts = TEMPLATES["apn"]["shift_types"]
    for wid in (ward_a, ward_b):
        for i, shift in enumerate(shifts):
            insert_shift_type(conn, tenant, wid, {"sort_order": i * 10} | shift)

    staff_a_ids: list[UUID] = []
    for i in range(6):
        row = insert_staff(
            conn,
            tenant,
            ward_a,
            {
                "code": f"FA{i + 1:02d}",
                "employee_no": f"S33A{i + 1:03d}",
                "name": f"双周一区护士{i + 1:02d}",
                "labels": ["N2"],
                "pools": ["rotating"],
                "target_minutes": 40 * 60,
            },
        )
        staff_a_ids.append(row["id"])
    for i in range(4):
        insert_staff(
            conn,
            tenant,
            ward_b,
            {
                "code": f"FB{i + 1:02d}",
                "employee_no": f"S33B{i + 1:03d}",
                "name": f"双周二区护士{i + 1:02d}",
                "labels": ["N2"],
                "pools": ["rotating"],
                "target_minutes": 40 * 60,
            },
        )

    nurse_user = admin.create_user(
        conn,
        tenant,
        "双周一区护士01",
        "nurse",
        [ward_a],
        staff_id=staff_a_ids[0],
        employee_no="S33A001",
    )
    nurse_token = admin.issue_token(conn, nurse_user)

    for sid in staff_a_ids[-2:]:
        conn.execute(
            """
            INSERT INTO staff_support_ward (
                id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (uuid7(), tenant, dept_id, sid, ward_a, ward_b, dept_head),
        )

    def _seed_rules(wid: UUID, a_min: int, p_min: int) -> None:
        raw_rules = [
            {
                "rule": {
                    "id": f"s33-cov-a-{wid.hex[:6]}",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"白班至少 {a_min} 人",
                    "params": {"shifts": {"codes": ["A"]}, "min": a_min},
                },
                "meta": {"source_level": "ward", "reason": "S33 双周验收覆盖底线"},
            },
            {
                "rule": {
                    "id": f"s33-cov-p-{wid.hex[:6]}",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": f"小夜班至少 {p_min} 人",
                    "params": {"shifts": {"codes": ["P"]}, "min": p_min},
                },
                "meta": {"source_level": "ward", "reason": "S33 双周验收覆盖底线"},
            },
        ]
        entries = [
            e.model_dump(mode="json")
            for e in stamp(
                [RuleEntry.model_validate(r) for r in raw_rules],
                [],
                str(dept_head),
                datetime.now(UTC),
            )
        ]
        conn.execute(
            "INSERT INTO rule_set_version "
            "(tenant_id, ward_id, version, rules, note, created_by, public_note) "
            "VALUES (%s, %s, 1, %s, %s, %s, true)",
            (tenant, wid, Jsonb(entries), "S33 双周验收规则", dept_head),
        )
        conn.execute(
            "UPDATE ward SET rule_set_version = 1, config_version = 1 WHERE id = %s",
            (wid,),
        )

    _seed_rules(ward_a, a_min=1, p_min=1)
    _seed_rules(ward_b, a_min=2, p_min=1)

    ward_a_w1, ward_a_w2 = uuid7(), uuid7()
    ward_b_w1, ward_b_w2 = uuid7(), uuid7()
    for pid, wid, s_d, e_d in (
        (ward_a_w1, ward_a, date(2027, 4, 5), date(2027, 4, 11)),
        (ward_a_w2, ward_a, date(2027, 4, 12), date(2027, 4, 18)),
        (ward_b_w1, ward_b, date(2027, 4, 5), date(2027, 4, 11)),
        (ward_b_w2, ward_b, date(2027, 4, 12), date(2027, 4, 18)),
    ):
        conn.execute(
            "INSERT INTO schedule_period "
            "(id, tenant_id, ward_id, start_date, end_date, holidays, approval_required) "
            "VALUES (%s, %s, %s, %s, %s, %s, true)",
            (pid, tenant, wid, s_d, e_d, []),
        )

    return {
        "department_id": str(dept_id),
        "ward_a": str(ward_a),
        "ward_b": str(ward_b),
        "ward_a_w1": str(ward_a_w1),
        "ward_a_w2": str(ward_a_w2),
        "ward_b_w1": str(ward_b_w1),
        "ward_b_w2": str(ward_b_w2),
        "dept_head_nurse_token": dept_token,
        "nurse_token": nurse_token,
    }


def seed_s36_oncall(conn: Conn, tenant: UUID) -> dict[str, str]:
    """Isolated campus/department/ward fixture for S36 tiered on-call browser acceptance."""
    campus_id = admin.create_site(conn, tenant, "S36_CAMPUS", "听班验收院区（合成）")
    dept_id = admin.create_department(
        conn, tenant, "DEPT_S36", "听班验收大科（合成）", campus_id=campus_id
    )
    ward_id = admin.create_ward(
        conn,
        tenant,
        "S36W",
        "听班验收病区（合成）",
        site_ids=[campus_id],
        department_id=dept_id,
    )

    shifts = TEMPLATES["apn"]["shift_types"]
    for i, shift in enumerate(shifts):
        insert_shift_type(conn, tenant, ward_id, {"sort_order": i * 10} | shift)

    staff_rows: list[dict[str, object]] = []
    for i in range(3):
        row = insert_staff(
            conn,
            tenant,
            ward_id,
            {
                "code": f"OC{i + 1:02d}",
                "employee_no": f"S36{i + 1:03d}",
                "name": f"听班验收护士{i + 1:02d}",
                "labels": ["N2"],
                "pools": ["rotating"],
                "target_minutes": 40 * 60,
            },
        )
        staff_rows.append(dict(row))

    period_id = uuid7()
    conn.execute(
        "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date, holidays) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (period_id, tenant, ward_id, date(2027, 6, 7), date(2027, 6, 13), []),
    )

    dept_head = admin.create_user(conn, tenant, "S36验收科护士长", "dept_head_nurse")
    admin.grant_org_scope(conn, tenant, dept_head, "department", dept_id, "write")
    dept_head_token = admin.issue_token(conn, dept_head)

    nursing_dept_writer = admin.create_user(conn, tenant, "S36验收护理部", "nursing_dept")
    admin.grant_org_scope(conn, tenant, nursing_dept_writer, "campus", campus_id, "write")
    nursing_dept_writer_token = admin.issue_token(conn, nursing_dept_writer)

    oc01_id = staff_rows[0]["id"]
    assert isinstance(oc01_id, UUID)
    nurse_user = admin.create_user(
        conn,
        tenant,
        "听班验收护士01",
        "nurse",
        [ward_id],
        staff_id=oc01_id,
        employee_no="S36001",
    )
    nurse_token = admin.issue_token(conn, nurse_user)

    return {
        "campus_id": str(campus_id),
        "department_id": str(dept_id),
        "ward_id": str(ward_id),
        "dept_head_nurse_token": dept_head_token,
        "nursing_dept_writer_token": nursing_dept_writer_token,
        "nurse_token": nurse_token,
        "nurse_staff_id": str(oc01_id),
        "nurse_code": "OC01",
        "nurse_name": "听班验收护士01",
    }


def seed_s37_hours_payroll(conn: Conn, tenant: UUID) -> dict[str, object]:
    """Isolated campus/department/ward with synthetic staff, work hours & tokens for S37 E2E."""
    campus_id = admin.create_site(conn, tenant, "S37_CAMPUS", "工时夜班费验收院区（合成）")
    dept_id = admin.create_department(
        conn, tenant, "S37_DEPT", "工时夜班费验收大科（合成）", campus_id=campus_id
    )
    ward_id = admin.create_ward(
        conn,
        tenant,
        "S37W",
        "工时夜班费验收病区（合成）",
        site_ids=[campus_id],
        department_id=dept_id,
    )

    shifts = TEMPLATES["apn"]["shift_types"]
    for i, shift in enumerate(shifts):
        shift_payload = {"sort_order": i * 10} | shift
        if shift.get("is_night"):
            shift_payload["night_allowance_eligible"] = True
        insert_shift_type(conn, tenant, ward_id, shift_payload)

    staff_rows: list[dict[str, object]] = []
    levels = ["N2", "N3", "N1"]
    for i, lvl in enumerate(levels):
        row = insert_staff(
            conn,
            tenant,
            ward_id,
            {
                "code": f"HP{i + 1:02d}",
                "employee_no": f"S37{i + 1:03d}",
                "name": f"工时验收护士{i + 1:02d}",
                "labels": [lvl],
                "pools": ["rotating"],
                "target_minutes": 40 * 60,
            },
        )
        staff_rows.append(dict(row))

    period_id = uuid7()
    conn.execute(
        "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date, holidays) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (period_id, tenant, ward_id, date(2026, 11, 24), date(2026, 11, 30), []),
    )

    head_user = admin.create_user(conn, tenant, "S37验收护士长", "head_nurse", [ward_id])
    head_token = admin.issue_token(conn, head_user)

    nursing_dept_writer = admin.create_user(conn, tenant, "S37验收护理部", "nursing_dept")
    admin.grant_org_scope(conn, tenant, nursing_dept_writer, "tenant", tenant, "write")
    nursing_dept_writer_token = admin.issue_token(conn, nursing_dept_writer)

    hp01_id = staff_rows[0]["id"]
    hp02_id = staff_rows[1]["id"]
    assert isinstance(hp01_id, UUID)
    assert isinstance(hp02_id, UUID)

    nurse_user = admin.create_user(
        conn,
        tenant,
        "工时验收护士01",
        "nurse",
        [ward_id],
        staff_id=hp01_id,
        employee_no="S37001",
    )
    nurse_token = admin.issue_token(conn, nurse_user)

    # Seed plan work_hour_entry rows in 2026-11:
    # 1) HP01 cross-midnight night shift on 2026-11-30 (workload 600 vs perf 480)
    # 2) HP01 non-perf training entry on 2026-11-29 (workload 240, perf_eligible=false -> perf 0)
    # 3) HP02 night shift on 2026-11-28 (workload 600, perf 480, night_allowance_eligible=true)
    night_entry_id = uuid7()
    conn.execute(
        """
        INSERT INTO work_hour_entry (
            id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month,
            caliber, source_kind, source_entity_id, source_version, idempotency_key,
            shift_code, workload_minutes, performance_minutes, is_night,
            night_allowance_eligible, overtime_eligible, perf_eligible, is_cross_midnight,
            note, created_by
        ) VALUES
            (%s, %s, %s, %s, %s, %s, '2026-11',
             'plan', 'published_plan', %s, 1, 'seed:s37:hp01:night',
             'N', 600, 480, true,
             true, false, true, true,
             '月末跨午夜夜班（2026-11-30 22:00-次日08:00）', %s),
            (%s, %s, %s, %s, %s, %s, '2026-11',
             'plan', 'published_plan', %s, 1, 'seed:s37:hp01:nonperf',
             'A', 240, 0, false,
             false, false, false, false,
             '非绩效口径培训班次', %s),
            (%s, %s, %s, %s, %s, %s, '2026-11',
             'plan', 'published_plan', %s, 1, 'seed:s37:hp02:night',
             'N', 600, 480, true,
             true, false, true, true,
             '夜班计划工时', %s)
        """,
        (
            night_entry_id,
            tenant,
            ward_id,
            hp01_id,
            ward_id,
            date(2026, 11, 30),
            str(period_id),
            head_user,
            uuid7(),
            tenant,
            ward_id,
            hp01_id,
            ward_id,
            date(2026, 11, 29),
            str(period_id),
            head_user,
            uuid7(),
            tenant,
            ward_id,
            hp02_id,
            ward_id,
            date(2026, 11, 28),
            str(period_id),
            head_user,
        ),
    )

    return {
        "campus_id": str(campus_id),
        "department_id": str(dept_id),
        "ward_id": str(ward_id),
        "period_id": str(period_id),
        "month": "2026-11",
        "next_month": "2026-12",
        "night_entry_id": str(night_entry_id),
        "head_nurse_token": head_token,
        "nursing_dept_writer_token": nursing_dept_writer_token,
        "nurse_token": nurse_token,
        "nurse_staff_id": str(hp01_id),
        "nurse_code": "HP01",
        "nurse_name": "工时验收护士01",
    }


def seed_s38_org_reports(conn: Conn, tenant: UUID, out: Path) -> dict[str, object]:
    """Isolated campus/department/ward with multi-caliber data, frozen month & Excel fixture."""
    campus_id = admin.create_site(conn, tenant, "S38_CAMPUS", "多维报表验收院区（合成）")
    dept_id = admin.create_department(
        conn, tenant, "S38_DEPT", "多维报表验收大科（合成）", campus_id=campus_id
    )
    ward_id = admin.create_ward(
        conn,
        tenant,
        "S38W",
        "多维报表验收病区（合成）",
        site_ids=[campus_id],
        department_id=dept_id,
    )

    shifts = TEMPLATES["apn"]["shift_types"]
    for i, shift in enumerate(shifts):
        shift_payload = {"sort_order": i * 10} | shift
        if shift.get("is_night"):
            shift_payload["night_allowance_eligible"] = True
        insert_shift_type(conn, tenant, ward_id, shift_payload)

    staff_rows: list[dict[str, object]] = []
    levels = ["N2", "N3", "N1"]
    for i, lvl in enumerate(levels):
        row = insert_staff(
            conn,
            tenant,
            ward_id,
            {
                "code": f"OR{i + 1:02d}",
                "employee_no": f"S38{i + 1:03d}",
                "name": f"报表验收护士{i + 1:02d}",
                "labels": [lvl],
                "pools": ["rotating"],
                "target_minutes": 40 * 60,
            },
        )
        staff_rows.append(dict(row))

    period_id = uuid7()
    conn.execute(
        "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date, holidays) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (period_id, tenant, ward_id, date(2026, 11, 2), date(2026, 11, 15), []),
    )

    head_user = admin.create_user(conn, tenant, "S38验收护士长", "head_nurse", [ward_id])
    head_token = admin.issue_token(conn, head_user)

    nursing_dept_writer = admin.create_user(conn, tenant, "S38验收护理部", "nursing_dept")
    admin.grant_org_scope(conn, tenant, nursing_dept_writer, "tenant", tenant, "write")
    nursing_dept_writer_token = admin.issue_token(conn, nursing_dept_writer)

    or01_id = staff_rows[0]["id"]
    or02_id = staff_rows[1]["id"]
    assert isinstance(or01_id, UUID)
    assert isinstance(or02_id, UUID)

    nurse_user = admin.create_user(
        conn,
        tenant,
        "报表验收护士01",
        "nurse",
        [ward_id],
        staff_id=or01_id,
        employee_no="S38001",
    )
    nurse_token = admin.issue_token(conn, nurse_user)

    # Seed campus night allowance standard (¥100.00 for N)
    conn.execute(
        """
        INSERT INTO night_allowance_standard (
            id, tenant_id, scope_level, scope_id, campus_id, shift_code, staff_level,
            unit_amount_cents, summer_multiplier, holiday_multiplier, effective_from,
            active, version, created_by, updated_by
        ) VALUES (%s, %s, 'campus', %s, %s, 'N', '*', 10000, 1.0, 1.0, %s, true, 1, %s, %s)
        """,
        (
            uuid7(),
            tenant,
            campus_id,
            campus_id,
            date(2026, 1, 1),
            nursing_dept_writer,
            nursing_dept_writer,
        ),
    )

    # Seed settled (frozen) night_allowance_claim for 2026-10 so gate punches in 2026-10
    # safely route to settlement_delta_record targeting 2026-11
    conn.execute(
        """
        INSERT INTO night_allowance_claim (
            id, tenant_id, ward_id, settlement_month, status,
            total_night_count, total_base_amount_cents, total_delta_amount_cents,
            total_payable_amount_cents, standard_snapshot, version, created_by,
            settled_by, settled_at
        ) VALUES (%s, %s, %s, '2026-10', 'settled', 0, 0, 0, 0, %s, 1, %s, %s, now())
        """,
        (
            uuid7(),
            tenant,
            ward_id,
            Jsonb({"seeded": True}),
            nursing_dept_writer,
            nursing_dept_writer,
        ),
    )

    # Seed multi-caliber work_hour_entry rows in 2026-11 for OR01 (N2) & OR02 (N3)
    conn.execute(
        """
        INSERT INTO work_hour_entry (
            id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month,
            caliber, source_kind, source_entity_id, source_version, idempotency_key,
            shift_code, workload_minutes, performance_minutes, is_night,
            night_allowance_eligible, overtime_eligible, perf_eligible, is_cross_midnight,
            note, created_by
        ) VALUES
            (%s, %s, %s, %s, %s, %s, '2026-11',
             'plan', 'published_plan', %s, 1, 'seed:s38:or01:plan-night',
             'N', 600, 480, true,
             true, false, true, true,
             'S38计划夜班', %s),
            (%s, %s, %s, %s, %s, %s, '2026-11',
             'adjusted', 'approved_adjustment', %s, 1, 'seed:s38:or01:adj',
             'A', 120, 120, false,
             false, true, true, false,
             'S38审批加班调整', %s),
            (%s, %s, %s, %s, %s, %s, '2026-11',
             'actual', 'actual_attendance', %s, 1, 'seed:s38:or01:actual-night',
             'N', 540, 480, true,
             true, false, true, true,
             'S38实绩夜班', %s),
            (%s, %s, %s, %s, %s, %s, '2026-11',
             'plan', 'published_plan', %s, 1, 'seed:s38:or02:plan-day',
             'A', 480, 480, false,
             false, false, true, false,
             'S38计划白班', %s),
            (%s, %s, %s, %s, %s, %s, '2026-11',
             'actual', 'actual_attendance', %s, 1, 'seed:s38:or02:actual-day',
             'A', 480, 480, false,
             false, false, true, false,
             'S38实绩白班', %s)
        """,
        (
            uuid7(),
            tenant,
            ward_id,
            or01_id,
            ward_id,
            date(2026, 11, 5),
            str(period_id),
            head_user,
            uuid7(),
            tenant,
            ward_id,
            or01_id,
            ward_id,
            date(2026, 11, 6),
            str(period_id),
            head_user,
            uuid7(),
            tenant,
            ward_id,
            or01_id,
            ward_id,
            date(2026, 11, 5),
            str(period_id),
            head_user,
            uuid7(),
            tenant,
            ward_id,
            or02_id,
            ward_id,
            date(2026, 11, 5),
            str(period_id),
            head_user,
            uuid7(),
            tenant,
            ward_id,
            or02_id,
            ward_id,
            date(2026, 11, 5),
            str(period_id),
            head_user,
        ),
    )

    # Write a synthetic attendance supplement .xlsx fixture for Tab 3 E2E
    excel_att_path = out / "s38-attendance-supplement.xlsx"
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "考勤补录"
    ws.append(
        ["打卡流水号", "工号", "代号", "打卡类型", "班次代码", "上班时间", "下班时间", "设备编号"]
    )
    ws.append(
        [
            "EXCEL-PUNCH-S38-001",
            "S38002",
            "OR02",
            "work",
            "A",
            "2026-11-12 08:00:00",
            "2026-11-12 16:00:00",
            "EXCEL-SUPP",
        ]
    )
    wb.save(excel_att_path)

    return {
        "campus_id": str(campus_id),
        "department_id": str(dept_id),
        "ward_id": str(ward_id),
        "ward_code": "S38W",
        "ward_name": "多维报表验收病区（合成）",
        "frozen_month": "2026-10",
        "month": "2026-11",
        "head_nurse_token": head_token,
        "nursing_dept_writer_token": nursing_dept_writer_token,
        "nurse_token": nurse_token,
        "nurse_staff_id": str(or01_id),
        "nurse_code": "OR01",
        "nurse_emp_no": "S38001",
        "excel_attendance_file": str(excel_att_path),
    }


def seed_s43_fixtures(conn: Conn, tenant: UUID) -> dict[str, object]:
    """Isolated 2-department, 3-ward fixture for S43A & S43B Chrome E2E acceptance."""
    campus_id = admin.create_site(conn, tenant, "S43_CAMPUS", "S43验收院区（合成）")
    dept_a = admin.create_department(
        conn, tenant, "DEPT_S43A", "S43内科大科（合成）", campus_id=campus_id
    )
    dept_b = admin.create_department(
        conn, tenant, "DEPT_S43B", "S43外科大科（合成）", campus_id=campus_id
    )
    ward_a1 = admin.create_ward(
        conn, tenant, "S43A1", "S43内科一区（合成）", site_ids=[campus_id], department_id=dept_a
    )
    ward_a2 = admin.create_ward(
        conn, tenant, "S43A2", "S43内科二区（合成）", site_ids=[campus_id], department_id=dept_a
    )
    ward_b1 = admin.create_ward(
        conn, tenant, "S43B1", "S43外科一区（合成）", site_ids=[campus_id], department_id=dept_b
    )

    shifts = TEMPLATES["apn"]["shift_types"]
    for wid in (ward_a1, ward_a2, ward_b1):
        for i, shift in enumerate(shifts):
            insert_shift_type(conn, tenant, wid, {"sort_order": i * 10} | shift)

    staff_a1: list[dict[str, object]] = []
    for i in range(4):
        row = insert_staff(
            conn,
            tenant,
            ward_a1,
            {
                "code": f"S43N{i + 1:02d}",
                "employee_no": f"S430{i + 1:02d}",
                "name": f"S43合成护士0{i + 1}",
                "labels": ["N3" if i < 2 else "N2"],
                "pools": ["rotating"],
                "mentor_qualified": i < 2,
                "target_minutes": 40 * 60,
            },
        )
        staff_a1.append(dict(row))

    head_a1 = admin.create_user(
        conn,
        tenant,
        "S43一区护士长",
        "head_nurse",
        [ward_a1],
        username="s43_head_a1",
        password="S43Head123",
    )
    dept_head_a = admin.create_user(
        conn,
        tenant,
        "S43内科科护长",
        "dept_head_nurse",
        username="s43_dept_a",
        password="S43Dept123",
    )
    admin.grant_org_scope(conn, tenant, dept_head_a, "department", dept_a, "write")
    nursing_s43 = admin.create_user(
        conn,
        tenant,
        "S43护理部主任",
        "nursing_dept",
        username="s43_nursing",
        password="S43Admin123",
    )
    admin.grant_org_scope(conn, tenant, nursing_s43, "tenant", tenant, "write")

    nurse_a1 = admin.create_user(
        conn,
        tenant,
        "S43合成护士01",
        "nurse",
        [ward_a1],
        staff_id=UUID(str(staff_a1[0]["id"])),
        employee_no="S43001",
        username="s43_nurse01",
        password="S43Nurse123",
    )
    nurse_a2 = admin.create_user(
        conn,
        tenant,
        "S43合成护士02",
        "nurse",
        [ward_a1],
        staff_id=UUID(str(staff_a1[1]["id"])),
        employee_no="S43002",
        username="s43_nurse02",
        password="S43Nurse123",
    )
    nurse_a3 = admin.create_user(
        conn,
        tenant,
        "S43合成护士03",
        "nurse",
        [ward_a1],
        staff_id=UUID(str(staff_a1[2]["id"])),
        employee_no="S43003",
    )

    # Seed one national rule + one ward coverage rule on ward_a1 for AC-08 upper-rule-lock testing
    raw_rules = [
        {
            "rule": {
                "id": "s43-nat-cov-a",
                "template": "T02",
                "priority": "hard",
                "business_label": "国家规范：白班至少 1 人",
                "params": {"shifts": {"codes": ["A"]}, "min": 1},
            },
            "meta": {"source_level": "national", "reason": "S43 国家基础覆盖规范"},
        },
        {
            "rule": {
                "id": "s43-ward-cov-p",
                "template": "T02",
                "priority": "hard",
                "business_label": "病区规范：小夜班至少 1 人",
                "params": {"shifts": {"codes": ["P"]}, "min": 1},
            },
            "meta": {"source_level": "ward", "reason": "S43 病区小夜班覆盖"},
        },
    ]
    entries = [
        e.model_dump(mode="json")
        for e in stamp(
            [RuleEntry.model_validate(r) for r in raw_rules],
            [],
            str(nursing_s43),
            datetime.now(UTC),
        )
    ]
    conn.execute(
        "INSERT INTO rule_set_version "
        "(tenant_id, ward_id, version, rules, note, created_by, public_note) "
        "VALUES (%s, %s, 1, %s, %s, %s, true)",
        (tenant, ward_a1, Jsonb(entries), "S43 验收规则集", nursing_s43),
    )
    conn.execute(
        "UPDATE ward SET rule_set_version = 1, config_version = 1 WHERE id = %s",
        (ward_a1,),
    )

    # Published period (2027-06-07 .. 2027-06-13) with clean 0-violation roster
    pub_period = uuid7()
    pub_period_row = conn.execute(
        "INSERT INTO schedule_period "
        "(id, tenant_id, ward_id, start_date, end_date, holidays, "
        "roster_version, published_version, approval_required) "
        "VALUES (%s, %s, %s, %s, %s, %s, 1, 1, false) "
        "RETURNING *",
        (pub_period, tenant, ward_a1, date(2027, 6, 7), date(2027, 6, 13), []),
    ).fetchone()
    assert pub_period_row is not None
    pub_input = store_input(
        conn,
        tenant_id=tenant,
        ward_id=ward_a1,
        period_id=pub_period,
        snap=build_snapshot(conn, ward_a1, pub_period_row),
        detail="S43 验收输入",
    )
    pub_cells = {
        "S43N01": ["A", "A", "A", "A", "A", "休", "休"],
        "S43N02": ["P", "P", "P", "P", "P", "休", "休"],
        "S43N03": ["A", "休", "休", "A", "A", "A", "A"],
        "S43N04": ["休", "P", "P", "休", "休", "P", "P"],
    }
    conn.execute(
        "INSERT INTO roster_version "
        "(id, tenant_id, ward_id, period_id, version, source, cells, input_id, "
        "rule_set_version, config_version, requests_version, hard_violations, "
        "publishable, created_by) "
        "VALUES (%s, %s, %s, %s, 1, 'manual', %s, %s, 1, 1, 0, 0, true, %s)",
        (uuid7(), tenant, ward_a1, pub_period, Jsonb(pub_cells), pub_input["id"], head_a1),
    )
    conn.execute(
        "INSERT INTO roster_publication "
        "(id, tenant_id, ward_id, period_id, version, kind, changes, notify, note, published_by) "
        "VALUES (%s, %s, %s, %s, 1, 'publish', '[]'::jsonb, %s, 'S43 初始发布', %s)",
        (uuid7(), tenant, ward_a1, pub_period, list(pub_cells.keys()), head_a1),
    )

    # Draft period (2027-06-14 .. 2027-06-20) with approval_required and pending weekly approval
    draft_period = uuid7()
    draft_period_row = conn.execute(
        "INSERT INTO schedule_period "
        "(id, tenant_id, ward_id, start_date, end_date, holidays, "
        "roster_version, published_version, approval_required) "
        "VALUES (%s, %s, %s, %s, %s, %s, 1, NULL, true) "
        "RETURNING *",
        (draft_period, tenant, ward_a1, date(2027, 6, 14), date(2027, 6, 20), []),
    ).fetchone()
    assert draft_period_row is not None
    draft_input = store_input(
        conn,
        tenant_id=tenant,
        ward_id=ward_a1,
        period_id=draft_period,
        snap=build_snapshot(conn, ward_a1, draft_period_row),
        detail="S43 验收输入",
    )
    draft_rv_id = uuid7()
    conn.execute(
        "INSERT INTO roster_version "
        "(id, tenant_id, ward_id, period_id, version, source, cells, input_id, "
        "rule_set_version, config_version, requests_version, hard_violations, "
        "publishable, created_by) "
        "VALUES (%s, %s, %s, %s, 1, 'manual', %s, %s, 1, 1, 0, 0, true, %s)",
        (draft_rv_id, tenant, ward_a1, draft_period, Jsonb(pub_cells), draft_input["id"], head_a1),
    )
    pending_approval_id = uuid7()
    conn.execute(
        "INSERT INTO roster_approval "
        "(id, tenant_id, ward_id, period_id, roster_version, "
        "rule_set_version, config_version, requests_version, "
        "status, submitted_by, submit_note) "
        "VALUES (%s, %s, %s, %s, 1, 1, 1, 0, 'pending_approval', %s, 'S43 H5 待审周班表')",
        (pending_approval_id, tenant, ward_a1, draft_period, head_a1),
    )

    return {
        "campus_id": str(campus_id),
        "dept_a_id": str(dept_a),
        "dept_b_id": str(dept_b),
        "ward_a1_id": str(ward_a1),
        "ward_a2_id": str(ward_a2),
        "ward_b1_id": str(ward_b1),
        "period_published_id": str(pub_period),
        "period_draft_id": str(draft_period),
        "pending_approval_id": str(pending_approval_id),
        "head_a1_token": admin.issue_token(conn, head_a1),
        "dept_head_a_token": admin.issue_token(conn, dept_head_a),
        "nursing_dept_token": admin.issue_token(conn, nursing_s43),
        "nurse_a1_token": admin.issue_token(conn, nurse_a1),
        "nurse_a2_token": admin.issue_token(conn, nurse_a2),
        "nurse_a1_staff_id": str(staff_a1[0]["id"]),
        "nurse_a2_staff_id": str(staff_a1[1]["id"]),
        "nurse_a3_user_id": str(nurse_a3),
        "nurse_a1_code": "S43N01",
        "nurse_a2_code": "S43N02",
        "accounts": {
            "head_a1": {"username": "s43_head_a1", "password": "S43Head123"},
            "dept_head_a": {"username": "s43_dept_a", "password": "S43Dept123"},
            "nursing_dept": {"username": "s43_nursing", "password": "S43Admin123"},
            "nurse_a1": {"username": "s43_nurse01", "password": "S43Nurse123"},
            "nurse_a2": {"username": "s43_nurse02", "password": "S43Nurse123"},
        },
    }


def main() -> None:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="nsched-e2e-"))
    pg = LocalCluster(root / "data", free_port(), find_bin_dir(), fast=True)
    pg.init()
    pg.start()
    try:
        pg.create_database(DBNAME)
        migrate.upgrade(pg.url(OWNER_ROLE, DBNAME))
        with connect_dicts(pg.dsn(OWNER_ROLE, DBNAME)) as conn:
            seeded = cli.seed_demo(conn, 30, "apn", seed=7)
            tenant = UUID(seeded["tenant"])
            grid_ward = admin.create_ward(conn, tenant, "GRID", "网格验收（合成）")
            grid_head = admin.create_user(conn, tenant, "网格验收护士长", "head_nurse", [grid_ward])
            grid = {"ward": str(grid_ward), "token": admin.issue_token(conn, grid_head)}
            multiward_head = admin.create_user(
                conn,
                tenant,
                "多科室验收护士长",
                "head_nurse",
                [UUID(seeded["ward"]), grid_ward],
            )
            multiward = {
                "token": admin.issue_token(conn, multiward_head),
                "wards": [seeded["ward"], str(grid_ward)],
            }
            demo_ward = UUID(seeded["ward"])
            ward_row = conn.execute(
                "SELECT department_id FROM ward WHERE id = %s", (demo_ward,)
            ).fetchone()
            dept_id: UUID | None = ward_row["department_id"] if ward_row else None
            if dept_id is None:
                dept_id = admin.create_department(conn, tenant, "DEMO_DEPT", "演示大科")
                conn.execute(
                    "UPDATE ward SET department_id = %s WHERE id = %s",
                    (dept_id, demo_ward),
                )
            dept_head_user = admin.create_user(conn, tenant, "演示科护士长", "dept_head_nurse")
            admin.grant_org_scope(conn, tenant, dept_head_user, "department", dept_id, "write")
            dept_head_nurse_token = admin.issue_token(conn, dept_head_user)
            specialist_user = admin.create_user(
                conn, tenant, "演示排班专员", "scheduler_specialist", [demo_ward]
            )
            specialist_token = admin.issue_token(conn, specialist_user)
            nursing_dept_user = admin.create_user(conn, tenant, "演示护理部", "nursing_dept")
            admin.grant_org_scope(conn, tenant, nursing_dept_user, "tenant", tenant, "write")
            nursing_dept_token = admin.issue_token(conn, nursing_dept_user)
            s32 = seed_s32_joint(conn, tenant)
            s33 = seed_s33_fortnight(conn, tenant)
            s36 = seed_s36_oncall(conn, tenant)
            s37 = seed_s37_hours_payroll(conn, tenant)
            s38 = seed_s38_org_reports(conn, tenant, out)
            unbound_nurse_user = admin.create_user(
                conn,
                tenant,
                "S35待绑定护士",
                "nurse",
                [demo_ward],
                trusted_employee_no="D0004",
            )
            unbound_nurse_token = admin.issue_token(conn, unbound_nurse_user)
            staff_s005 = conn.execute(
                "SELECT id FROM staff WHERE ward_id = %s AND employee_no = 'D0005' "
                "AND archived_at IS NULL",
                (demo_ward,),
            ).fetchone()
            assert staff_s005 is not None
            nurse_b_user = admin.create_user(
                conn,
                tenant,
                "合成护士05",
                "nurse",
                [demo_ward],
                staff_id=staff_s005["id"],
                employee_no="D0005",
            )
            nurse_b_token = admin.issue_token(conn, nurse_b_user)
            s35 = {
                "unbound_nurse_token": unbound_nurse_token,
                "unbound_target_employee_no": "D0004",
                "unbound_target_name": "合成护士04",
                "nurse_b_token": nurse_b_token,
                "nurse_b_staff_id": str(staff_s005["id"]),
            }
            # Seed synthetic demo username/password credentials without changing any tokens
            head_tok_row = conn.execute(
                "SELECT user_id FROM api_token WHERE token_hash = %s",
                (admin.hash_token(seeded["head_nurse_token"]),),
            ).fetchone()
            nurse_tok_row = conn.execute(
                "SELECT user_id FROM api_token WHERE token_hash = %s",
                (admin.hash_token(seeded["nurse_token"]),),
            ).fetchone()
            if head_tok_row is not None:
                admin.set_user_credentials(
                    conn,
                    head_tok_row["user_id"],
                    username="demo_head_nurse",
                    password="DemoHead123",
                )
            if nurse_tok_row is not None:
                admin.set_user_credentials(
                    conn,
                    nurse_tok_row["user_id"],
                    username="demo_nurse01",
                    password="DemoNurse123",
                )
            admin.set_user_credentials(
                conn, nurse_b_user, username="demo_nurse05", password="DemoNurse123"
            )
            admin.set_user_credentials(
                conn, dept_head_user, username="demo_dept_head", password="DemoDept123"
            )
            admin.set_user_credentials(
                conn, nursing_dept_user, username="demo_nursing_dept", password="DemoAdmin123"
            )
            admin.set_user_credentials(
                conn, specialist_user, username="demo_specialist", password="DemoSpec123"
            )
            s43_tenant = admin.create_tenant(conn, "S43验收医院（合成）")
            s43 = seed_s43_fixtures(conn, s43_tenant) | {
                "tenant_id": str(s43_tenant),
                "demo_credentials": {
                    "head_nurse": {"username": "demo_head_nurse", "password": "DemoHead123"},
                    "nurse": {"username": "demo_nurse01", "password": "DemoNurse123"},
                    "nurse_b": {"username": "demo_nurse05", "password": "DemoNurse123"},
                    "dept_head_nurse": {"username": "demo_dept_head", "password": "DemoDept123"},
                    "nursing_dept": {"username": "demo_nursing_dept", "password": "DemoAdmin123"},
                    "specialist": {"username": "demo_specialist", "password": "DemoSpec123"},
                },
            }
        info = seeded | {
            "dsn": pg.dsn(APP_ROLE, DBNAME),
            "fixtures": fixtures(out),
            "grid": grid,
            "multiward": multiward,
            "nursing_dept_token": nursing_dept_token,
            "dept_head_nurse_token": dept_head_nurse_token,
            "specialist_token": specialist_token,
            "s32": s32,
            "s33": s33,
            "s35": s35,
            "s36": s36,
            "s37": s37,
            "s38": s38,
            "s43": s43,
        }
        print(json.dumps(info, ensure_ascii=False), flush=True)
        sys.stdin.read()  # until the test runner closes our stdin
    finally:
        pg.stop()
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
