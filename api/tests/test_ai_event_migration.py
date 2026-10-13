"""S19 AC-07/08: schema rollback must not reactivate suppressed model wake-ups."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

import psycopg
import pytest
from alembic import command
from sqlalchemy.exc import DBAPIError

from nsched_api import admin, migrate
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster


@pytest.fixture
def event_database(cluster: LocalCluster) -> Iterator[tuple[str, str, str]]:
    name = f"nsched_event_rollback_{uuid.uuid4().hex[:12]}"
    cluster.create_database(name)
    try:
        url = cluster.url(OWNER_ROLE, name)
        migrate.upgrade(url, "0010")
        yield url, cluster.dsn(OWNER_ROLE, name), cluster.dsn(APP_ROLE, name)
    finally:
        cluster.drop_database(name)


def seed_event(conn: psycopg.Connection, *, suppressed: bool) -> uuid.UUID:
    tenant = admin.create_tenant(conn, "合成事件迁移医院")
    ward = admin.create_ward(conn, tenant, "W1", "合成事件迁移科室")
    user = admin.create_user(conn, tenant, "合成管理者", "head_nurse", [ward])
    session, proposal, event = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    conn.execute(
        "INSERT INTO ai_session (id, tenant_id, ward_id, user_id, dsh_session_id) "
        "VALUES (%s, %s, %s, %s, %s)",
        (session, tenant, ward, user, f"synthetic-{session}"),
    )
    conn.execute(
        "INSERT INTO proposal (id, tenant_id, ward_id, ai_session_id, kind, target_rule_id, "
        "origin, quote, draft, base_version, preview, expires_at, status) "
        "VALUES (%s, %s, %s, %s, 'rule.create', 'synthetic-rule', 'interview', "
        "'', '{}', 0, '{}', now() + interval '1 day', 'rejected')",
        (proposal, tenant, ward, session),
    )
    conn.execute(
        "INSERT INTO ai_event (id, tenant_id, ai_session_id, proposal_id, status, "
        "request_id, suppressed_at) VALUES (%s, %s, %s, %s, 'rejected', %s, "
        "CASE WHEN %s THEN now() ELSE NULL END)",
        (event, tenant, session, proposal, f"synthetic-{event}", suppressed),
    )
    return event


def assert_guard_error(error: BaseException | None) -> None:
    assert isinstance(error, DBAPIError)
    assert isinstance(error.orig, psycopg.Error)
    assert error.orig.sqlstate == "P0001"  # Explicit refusal, never a lock/statement timeout.
    assert "Suppressed AI events exist; restore a compatible backup" in str(error)


def test_downgrade_preserves_existing_suppression(event_database: tuple[str, str, str]) -> None:
    url, dsn, app_dsn = event_database
    with psycopg.connect(dsn, autocommit=True) as conn:
        event = seed_event(conn, suppressed=True)
        before = conn.execute(
            "SELECT delivered_at, suppressed_at FROM ai_event WHERE id = %s", (event,)
        ).fetchone()
    with pytest.raises(DBAPIError) as caught:
        command.downgrade(migrate.config(url), "0009")
    assert_guard_error(caught.value)
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0010",)
        assert (
            conn.execute(
                "SELECT delivered_at, suppressed_at FROM ai_event WHERE id = %s", (event,)
            ).fetchone()
            == before
        )
    with psycopg.connect(app_dsn) as conn:
        assert conn.execute("SELECT * FROM claim_ai_events(20, 60)").fetchall() == []


def test_downgrade_waits_for_suppression_writer_then_refuses(
    event_database: tuple[str, str, str],
) -> None:
    url, dsn, app_dsn = event_database
    with psycopg.connect(dsn, autocommit=True) as conn:
        event = seed_event(conn, suppressed=False)
    with psycopg.connect(dsn) as writer, psycopg.connect(dsn, autocommit=True) as observer:
        updated = writer.execute(
            "UPDATE ai_event SET suppressed_at = now(), "
            "last_error = 'AI_SESSION_PRIVACY_UPGRADE_REQUIRED' WHERE id = %s "
            "RETURNING suppressed_at",
            (event,),
        ).fetchone()
        assert updated is not None
        suppressed_at = updated[0]
        with ThreadPoolExecutor(max_workers=1) as pool:
            cfg = migrate.config(url + "?options=-c+statement_timeout=15000")
            downgrade = pool.submit(command.downgrade, cfg, "0009")
            try:
                deadline = monotonic() + 10
                while True:
                    waiting = observer.execute(
                        "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted "
                        "AND mode = 'AccessExclusiveLock' AND relation = 'ai_event'::regclass "
                        "AND database = (SELECT oid FROM pg_database "
                        "WHERE datname = current_database()) "
                        "AND %s = ANY(pg_blocking_pids(pid)))",
                        (writer.info.backend_pid,),
                    ).fetchone()
                    if waiting == (True,):
                        break
                    assert not downgrade.done(), "downgrade ended without waiting for suppression"
                    assert monotonic() < deadline, "downgrade never reached the real writer lock"
                    sleep(0.01)  # Only throttles polling; pg_locks establishes the barrier.
            finally:
                writer.commit()
            assert_guard_error(downgrade.exception(timeout=10))
        assert observer.execute("SELECT version_num FROM alembic_version").fetchone() == ("0010",)
        assert observer.execute(
            "SELECT delivered_at, suppressed_at, last_error, attempts FROM ai_event WHERE id = %s",
            (event,),
        ).fetchone() == (None, suppressed_at, "AI_SESSION_PRIVACY_UPGRADE_REQUIRED", 0)
    with psycopg.connect(app_dsn) as conn:
        assert conn.execute("SELECT * FROM claim_ai_events(20, 60)").fetchall() == []


def test_empty_database_can_downgrade_and_upgrade_without_widening_claim_permissions(
    event_database: tuple[str, str, str],
) -> None:
    url, dsn, app_dsn = event_database
    for revision in ("0010", "0009", "0010"):
        if revision == "0009":
            command.downgrade(migrate.config(url), revision)
        else:
            migrate.upgrade(url, revision)
        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (revision,)
            row = conn.execute(
                "SELECT p.prosecdef, p.proconfig, "
                "EXISTS (SELECT 1 FROM aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) "
                "WHERE grantee = 0 AND privilege_type = 'EXECUTE') "
                "FROM pg_proc p WHERE p.oid = 'claim_ai_events(integer,integer)'::regprocedure"
            ).fetchone()
            assert row == (True, ["search_path=public"], False)
            column = conn.execute(
                "SELECT data_type, is_nullable FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'ai_event' "
                "AND column_name = 'suppressed_at'"
            ).fetchone()
            assert column == (("timestamp with time zone", "YES") if revision == "0010" else None)
            assert conn.execute(
                "SELECT relrowsecurity FROM pg_class WHERE oid = 'ai_event'::regclass"
            ).fetchone() == (True,)
            assert conn.execute(
                "SELECT policyname FROM pg_policies WHERE schemaname = 'public' "
                "AND tablename = 'ai_event'"
            ).fetchall() == [("tenant_isolation",)]
        with psycopg.connect(app_dsn) as conn:
            assert conn.execute("SELECT * FROM claim_ai_events(20, 60)").fetchall() == []
