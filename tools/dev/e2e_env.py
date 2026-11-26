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
from datetime import date, timedelta
from pathlib import Path
from uuid import UUID

from openpyxl import Workbook

from nsched_api import admin, cli, migrate
from nsched_api.db import connect_dicts
from nsched_api.domain.staff_import import COLUMNS
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster, find_bin_dir, free_port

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
            nursing_dept_token = admin.issue_token(conn, nursing_dept_user)
        info = seeded | {
            "dsn": pg.dsn(APP_ROLE, DBNAME),
            "fixtures": fixtures(out),
            "grid": grid,
            "multiward": multiward,
            "nursing_dept_token": nursing_dept_token,
            "dept_head_nurse_token": dept_head_nurse_token,
            "specialist_token": specialist_token,
        }
        print(json.dumps(info, ensure_ascii=False), flush=True)
        sys.stdin.read()  # until the test runner closes our stdin
    finally:
        pg.stop()
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
