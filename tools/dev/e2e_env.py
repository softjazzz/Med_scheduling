"""Throwaway environment for the browser tests (S08 AC-20).

Starts a private PostgreSQL instance in a temp directory, migrates, seeds the
synthetic demo hospital and writes Excel fixtures. Prints one JSON line with the
connection string and tokens, then waits until stdin closes, stops the instance
and deletes the directory. Synthetic data only.

    uv run --project api python tools/dev/e2e_env.py <out_dir>
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

from openpyxl import Workbook

from nsched_api import cli, migrate
from nsched_api.db import connect_dicts
from nsched_api.domain.staff_import import COLUMNS
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster, find_bin_dir, free_port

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
    paths = {}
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
        info = seeded | {"dsn": pg.dsn(APP_ROLE, DBNAME), "fixtures": fixtures(out)}
        print(json.dumps(info, ensure_ascii=False), flush=True)
        sys.stdin.read()  # until the test runner closes our stdin
    finally:
        pg.stop()
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
