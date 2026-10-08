"""Local development database (S03 plan section 2).

A private PostgreSQL instance built from the locally installed binaries, under
%LOCALAPPDATA%/nsched/pgdata on port 55432. It never touches any existing
PostgreSQL service. Synthetic data only.

Usage (from the repo root):
    uv run --project api python tools/dev/pg.py start     # init on first use, migrate
    uv run --project api python tools/dev/pg.py seed      # synthetic demo hospital
    uv run --project api python tools/dev/pg.py env       # connection strings for the API
    uv run --project api python tools/dev/pg.py stop
    uv run --project api python tools/dev/pg.py reset     # stop and delete all data
"""

from __future__ import annotations

import argparse
import os
import shutil
from pathlib import Path

from nsched_api import cli, migrate
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster, find_bin_dir

PORT = 55432
DBNAME = "nsched_dev"
HOME = Path(os.environ.get("NSCHED_DEV_HOME") or Path(os.environ["LOCALAPPDATA"]) / "nsched")
TOKENS = HOME / "dev-tokens.json"


def cluster() -> LocalCluster:
    return LocalCluster(HOME / "pgdata", PORT, find_bin_dir())


def start() -> LocalCluster:
    pg = cluster()
    if not pg.initialised:
        pg.init()
    if not pg.is_running():
        pg.start()
    pg.create_database(DBNAME)
    migrate.upgrade(pg.url(OWNER_ROLE, DBNAME))
    return pg


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["start", "stop", "status", "seed", "env", "reset"])
    args = parser.parse_args()
    pg = cluster()
    if args.command == "start":
        start()
        print(f"running on 127.0.0.1:{PORT}, data in {pg.data_dir}")
    elif args.command == "stop":
        if pg.is_running():
            pg.stop()
        print("stopped")
    elif args.command == "status":
        print("running" if pg.initialised and pg.is_running() else "stopped")
    elif args.command == "seed":
        start()
        os.environ["NSCHED_OWNER_DSN"] = pg.dsn(OWNER_ROLE, DBNAME)
        cli.main(["seed-demo", "--tokens-file", str(TOKENS)])
    elif args.command == "env":
        print(f"NSCHED_DATABASE_DSN={pg.dsn(APP_ROLE, DBNAME)}")
        print(f"NSCHED_OWNER_DSN={pg.dsn(OWNER_ROLE, DBNAME)}")
        print(f"# demo tokens: {TOKENS}")
    elif args.command == "reset":
        if pg.initialised and pg.is_running():
            pg.stop()
        shutil.rmtree(pg.data_dir, ignore_errors=True)
        TOKENS.unlink(missing_ok=True)
        print("reset")


if __name__ == "__main__":
    main()
