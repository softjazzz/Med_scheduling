"""A private PostgreSQL instance built from the locally installed binaries (S03 AC-28).

Used by the test suite (throwaway instance in a temp directory) and by the dev
script (persistent instance under %LOCALAPPDATA%). It never touches an existing
PostgreSQL service: it creates its own data directory, listens only on
127.0.0.1 on its own port, and uses trust authentication for local connections.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import sql

OWNER_ROLE = "nsched_owner"
APP_ROLE = "nsched_app"
SUPERUSER = "postgres"

_KNOWN_BIN_DIRS = (
    r"D:\Program Files\PostgreSQL\18\bin",
    r"C:\Program Files\PostgreSQL\18\bin",
    r"C:\Program Files\PostgreSQL\17\bin",
    r"C:\Program Files\PostgreSQL\16\bin",
)


def find_bin_dir() -> Path:
    """``NSCHED_PG_BIN``, then ``PATH``, then common Windows/Linux PostgreSQL install locations."""
    configured = os.environ.get("NSCHED_PG_BIN")
    if configured:
        return Path(configured)
    found = shutil.which("initdb")
    if found:
        return Path(found).parent
    for candidate in _KNOWN_BIN_DIRS:
        if (Path(candidate) / "initdb.exe").exists():
            return Path(candidate)
    linux_root = Path("/usr/lib/postgresql")
    if linux_root.is_dir():
        for ver_dir in sorted(
            linux_root.iterdir(),
            key=lambda p: int(p.name) if p.name.isdigit() else -1,
            reverse=True,
        ):
            bin_dir = ver_dir / "bin"
            if (bin_dir / "initdb").exists():
                return bin_dir
    raise RuntimeError("PostgreSQL binaries not found; set NSCHED_PG_BIN to the bin directory")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@dataclass
class LocalCluster:
    data_dir: Path
    port: int
    bin_dir: Path
    fast: bool = False  # fsync off: for throwaway test instances only

    def _run(self, tool: str, *args: str) -> None:
        subprocess.run(
            [str(self.bin_dir / tool), *args],
            check=True,
            capture_output=True,
            text=True,
        )

    @property
    def initialised(self) -> bool:
        return (self.data_dir / "PG_VERSION").exists()

    def init(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._run(
            "initdb",
            "-D",
            str(self.data_dir),
            "-U",
            SUPERUSER,
            "-A",
            "trust",
            "-E",
            "UTF8",
            "--locale=C",
            "--no-instructions",
        )

    def start(self) -> None:
        options = f"-p {self.port} -c listen_addresses=127.0.0.1"
        if self.fast:
            options += " -c fsync=off -c synchronous_commit=off -c full_page_writes=off"
        # The server inherits pg_ctl's standard handles; captured pipes would never
        # close on Windows, so discard them (the server logs to server.log).
        result = subprocess.run(
            [
                str(self.bin_dir / "pg_ctl"),
                "-D",
                str(self.data_dir),
                "-l",
                str(self.data_dir / "server.log"),
                "-o",
                options,
                "-w",
                "start",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if result.returncode != 0:
            log = self.data_dir / "server.log"
            tail = log.read_text(errors="replace")[-2000:] if log.exists() else ""
            raise RuntimeError(f"pg_ctl start failed ({result.returncode}): {tail}")

    def stop(self) -> None:
        self._run("pg_ctl", "-D", str(self.data_dir), "-m", "fast", "-w", "stop")

    def is_running(self) -> bool:
        result = subprocess.run(
            [str(self.bin_dir / "pg_ctl"), "-D", str(self.data_dir), "status"],
            capture_output=True,
            text=True,
        )
        return result.returncode == 0

    def dsn(self, user: str, dbname: str) -> str:
        return f"host=127.0.0.1 port={self.port} user={user} dbname={dbname}"

    def url(self, user: str, dbname: str) -> str:
        return f"postgresql+psycopg://{user}@127.0.0.1:{self.port}/{dbname}"

    def create_database(self, dbname: str) -> None:
        """Roles and an empty database owned by the owner role (idempotent)."""
        with psycopg.connect(self.dsn(SUPERUSER, "postgres"), autocommit=True) as conn:
            for role in (OWNER_ROLE, APP_ROLE):
                exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
                if exists.fetchone() is None:
                    conn.execute(
                        sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS").format(
                            sql.Identifier(role)
                        )
                    )
            exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,))
            if exists.fetchone() is None:
                conn.execute(
                    sql.SQL("CREATE DATABASE {} OWNER {} ENCODING 'UTF8'").format(
                        sql.Identifier(dbname), sql.Identifier(OWNER_ROLE)
                    )
                )
        with psycopg.connect(self.dsn(SUPERUSER, dbname), autocommit=True) as conn:
            conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            conn.execute(
                sql.SQL("GRANT ALL ON SCHEMA public TO {}").format(sql.Identifier(OWNER_ROLE))
            )
            conn.execute(
                sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(APP_ROLE))
            )

    def drop_database(self, dbname: str) -> None:
        with psycopg.connect(self.dsn(SUPERUSER, "postgres"), autocommit=True) as conn:
            conn.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(dbname))
            )
