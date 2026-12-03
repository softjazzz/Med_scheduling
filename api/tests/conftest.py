"""Shared fixtures: a throwaway PostgreSQL instance (S03 AC-28) and seeded tenants."""

from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from nsched_api import admin, migrate
from nsched_api.app import create_app
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster, find_bin_dir, free_port
from nsched_api.settings import Settings

DBNAME = "nsched_test"

ALL_TABLES = (
    "support_ward_request, leave_request, "
    "oncall_event, oncall_schedule_entry, oncall_rotation_member, oncall_definition, "
    "bcc_notification, open_shift, ward_leave_coverage_rule, schedule_change_request, "
    "roster_approval, rule_governance_switch, staff_pregnancy_lactation, user_org_scope, "
    "ai_message_preview, ai_event, proposal, ai_session, "
    "pattern_decision, roster_publication, ledger_opening, solve_result, roster_version, "
    "solve_job, solve_input, period_request, schedule_period, "
    "idempotency_record, audit_event, rule_set_version, shift_type, hospital_shift_template, "
    "staff, api_token, user_ward, app_user, ward_site, ward, department, site, tenant"
)


@pytest.fixture(scope="session")
def cluster() -> Iterator[LocalCluster]:
    root = Path(tempfile.mkdtemp(prefix="nsched-pg-"))
    pg = LocalCluster(root / "data", free_port(), find_bin_dir(), fast=True)
    pg.init()
    pg.start()
    try:
        pg.create_database(DBNAME)
        migrate.upgrade(pg.url(OWNER_ROLE, DBNAME))
        yield pg
    finally:
        pg.stop()
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def owner(cluster: LocalCluster) -> Iterator[psycopg.Connection]:
    """Owner connection (bypasses RLS) on a freshly emptied database."""
    with psycopg.connect(cluster.dsn(OWNER_ROLE, DBNAME), autocommit=True) as conn:
        conn.execute(f"TRUNCATE {ALL_TABLES} CASCADE")
        yield conn


@pytest.fixture
def app_dsn(cluster: LocalCluster) -> str:
    return cluster.dsn(APP_ROLE, DBNAME)


# -- seeded world and HTTP clients -------------------------------------------------------


@dataclass
class World:
    tenant: uuid.UUID
    other_tenant: uuid.UUID
    ward: uuid.UUID  # 心内科, sites main + branch
    sibling_ward: uuid.UUID  # same tenant, head nurse has no access
    foreign_ward: uuid.UUID  # other tenant
    head_nurse: uuid.UUID
    head_token: str
    nurse_token: str
    foreign_token: str  # head nurse of the other tenant


@pytest.fixture
def world(owner: psycopg.Connection) -> World:
    t = admin.create_tenant(owner, "演示医院")
    main = admin.create_site(owner, t, "main", "本部")
    branch = admin.create_site(owner, t, "branch", "分院")
    ward = admin.create_ward(owner, t, "W1", "心内科", [main, branch])
    sibling = admin.create_ward(owner, t, "W2", "骨科", [main])
    head = admin.create_user(owner, t, "护士长甲", "head_nurse", [ward])
    nurse = admin.create_user(owner, t, "护士乙", "nurse", [ward])
    o = admin.create_tenant(owner, "其他医院")
    foreign = admin.create_ward(owner, o, "W1", "心内科")
    foreign_head = admin.create_user(owner, o, "护士长丙", "head_nurse", [foreign])
    return World(
        tenant=t,
        other_tenant=o,
        ward=ward,
        sibling_ward=sibling,
        foreign_ward=foreign,
        head_nurse=head,
        head_token=admin.issue_token(owner, head),
        nurse_token=admin.issue_token(owner, nurse),
        foreign_token=admin.issue_token(owner, foreign_head),
    )


@pytest.fixture
def app(app_dsn: str) -> FastAPI:
    return create_app(privacy_settings(app_dsn))


def privacy_settings(dsn: str, **overrides: Any) -> Settings:
    """Fresh synthetic keyring per test app; never consume host privacy secrets."""
    return Settings(
        database_dsn=dsn,
        privacy_active_key_id="synthetic-test-key",
        privacy_keys={"synthetic-test-key": os.urandom(32)},
        **overrides,
    )


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


class Api:
    """Thin HTTP helper: bearer token plus a fresh idempotency key per write."""

    def __init__(self, client: TestClient, token: str | None) -> None:
        self.client = client
        self.token = token

    def headers(self, key: str | None = "auto") -> dict[str, str]:
        h = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        if key == "auto":
            h["Idempotency-Key"] = str(uuid.uuid4())
        elif key is not None:
            h["Idempotency-Key"] = key
        return h

    def get(self, path: str, **kw: Any):
        return self.client.get("/api/v1" + path, headers=self.headers(None), **kw)

    def post(self, path: str, json: Any = None, key: str | None = "auto", **kw: Any):
        return self.client.post("/api/v1" + path, json=json, headers=self.headers(key), **kw)

    def put(self, path: str, json: Any = None, key: str | None = "auto", **kw: Any):
        return self.client.put("/api/v1" + path, json=json, headers=self.headers(key), **kw)

    def patch(self, path: str, json: Any = None, key: str | None = "auto", **kw: Any):
        return self.client.patch("/api/v1" + path, json=json, headers=self.headers(key), **kw)

    def delete(self, path: str, json: Any = None, key: str | None = "auto", **kw: Any):
        return self.client.request(
            "DELETE", "/api/v1" + path, json=json, headers=self.headers(key), **kw
        )


@pytest.fixture
def head(client: TestClient, world: World) -> Api:
    return Api(client, world.head_token)


@pytest.fixture
def nurse(client: TestClient, world: World) -> Api:
    return Api(client, world.nurse_token)


def assert_problem(resp, status: int, code: str) -> dict:
    """RFC 9457 body with our stable code and the response's trace id (AC-11)."""
    assert resp.status_code == status, resp.text
    assert resp.headers["content-type"].startswith("application/problem+json")
    body = resp.json()
    assert body["code"] == code, body
    assert body["status"] == status
    assert body["title"] and "detail" in body
    assert body["trace_id"] == resp.headers["X-Trace-Id"]
    return body
