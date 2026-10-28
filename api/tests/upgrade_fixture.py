"""Only newly created synthetic databases for upgrade/recovery CLI acceptance."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import psycopg
import pytest

from nsched_api import admin, migrate
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster


@dataclass(frozen=True)
class UpgradeDatabase:
    cluster: LocalCluster
    name: str
    tenant: uuid.UUID
    ward: uuid.UUID
    user: uuid.UUID

    @property
    def dsn(self) -> str:
        return self.cluster.dsn(OWNER_ROLE, self.name)

    @property
    def url(self) -> str:
        return self.cluster.url(OWNER_ROLE, self.name)


@pytest.fixture
def upgrade_database(cluster: LocalCluster) -> Iterator[UpgradeDatabase]:
    name = f"nsched_upgrade_{uuid.uuid4().hex[:12]}"
    cluster.create_database(name)
    try:
        migrate.upgrade(cluster.url(OWNER_ROLE, name), "0007")
        with psycopg.connect(cluster.dsn(OWNER_ROLE, name), autocommit=True) as conn:
            tenant = admin.create_tenant(conn, "合成升级医院")
            ward = admin.create_ward(conn, tenant, "UPGRADE", "合成升级科室")
            user = admin.create_user(conn, tenant, "合成升级护士长", "head_nurse", [ward])
        yield UpgradeDatabase(cluster, name, tenant, ward, user)
    finally:
        cluster.drop_database(name)


def isolated_env(db: UpgradeDatabase, *, keys: dict[str, bytes] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NSCHED_", "PG"))}
    keys = keys if keys is not None else {"synthetic-upgrade": os.urandom(32)}
    env.update(
        NSCHED_OWNER_DSN=db.dsn,
        NSCHED_PRIVACY_ACTIVE_KEY_ID=next(iter(keys), "synthetic-missing"),
        NSCHED_PRIVACY_KEYS_JSON=json.dumps(
            {kid: base64.b64encode(key).decode("ascii") for kid, key in keys.items()}
        ),
    )
    return env


def preflight(
    db: UpgradeDatabase, phase: str, report: Path, *, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "nsched_api.upgrade_preflight",
            phase,
            "--tenant",
            str(db.tenant),
            "--ward",
            str(db.ward),
            "--confirm-stopped",
            "--report",
            str(report),
        ],
        env=env if env is not None else isolated_env(db),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )


__all__ = ["APP_ROLE", "UpgradeDatabase", "isolated_env", "preflight", "upgrade_database"]
