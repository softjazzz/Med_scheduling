"""S19 AC-08: schema rollback cannot erase the only copy of private content."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

import psycopg
import pytest
from alembic import command
from psycopg.types.json import Jsonb
from sqlalchemy.exc import DBAPIError

from nsched_api import admin, migrate
from nsched_api.pgcluster import OWNER_ROLE, LocalCluster
from nsched_api.privacy_crypto import PrivacyCipher, PrivacyContext


@pytest.fixture
def rollback_database(cluster: LocalCluster) -> Iterator[tuple[str, str]]:
    """Separate database: never downgrade the shared test schema or an existing service."""
    name = f"nsched_privacy_rollback_{uuid.uuid4().hex[:12]}"
    cluster.create_database(name)
    url = cluster.url(OWNER_ROLE, name)
    try:
        migrate.upgrade(url, "0008")
        yield url, cluster.dsn(OWNER_ROLE, name)
    finally:
        cluster.drop_database(name)


@pytest.mark.parametrize("entity_type", ["rule_set_version", "proposal"])
def test_downgrade_rejects_private_envelopes_without_losing_columns_or_ciphertext(
    rollback_database: tuple[str, str], entity_type: str
) -> None:
    url, dsn = rollback_database
    cipher = PrivacyCipher(active_key_id="synthetic-test", keys={"synthetic-test": os.urandom(32)})
    with psycopg.connect(dsn, autocommit=True) as conn:
        tenant = admin.create_tenant(conn, "合成迁移医院")
        ward = admin.create_ward(conn, tenant, "W1", "合成迁移科室")
        user = admin.create_user(conn, tenant, "合成管理者", "head_nurse", [ward])
        entity_id = ward if entity_type == "rule_set_version" else uuid.uuid4()
        context = PrivacyContext(tenant, ward, entity_type, entity_id, "private_fields", 1)
        original = {"reason": "合成回滚保护私密内容"}
        envelope = cipher.seal_json(original, context)
        if entity_type == "rule_set_version":
            conn.execute(
                "INSERT INTO rule_set_version "
                "(tenant_id, ward_id, version, rules, created_by, private_fields) "
                "VALUES (%s, %s, 1, '[]', %s, %s)",
                (tenant, ward, user, Jsonb(envelope)),
            )
        else:
            session = uuid.uuid4()
            conn.execute(
                "INSERT INTO ai_session (id, tenant_id, ward_id, user_id, dsh_session_id) "
                "VALUES (%s, %s, %s, %s, %s)",
                (session, tenant, ward, user, f"synthetic-{session}"),
            )
            conn.execute(
                "INSERT INTO proposal "
                "(id, tenant_id, ward_id, ai_session_id, kind, target_rule_id, origin, "
                "quote, draft, base_version, preview, expires_at, private_fields) "
                "VALUES (%s, %s, %s, %s, 'rule.create', 'synthetic-rule', 'interview', "
                "'', '{}', 0, '{}', now() + interval '1 day', %s)",
                (entity_id, tenant, ward, session, Jsonb(envelope)),
            )

    with pytest.raises(DBAPIError, match="Private data exists; restore a compatible backup"):
        command.downgrade(migrate.config(url), "0007")

    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0008",)
        if entity_type == "rule_set_version":
            row = conn.execute(
                "SELECT private_fields FROM rule_set_version WHERE ward_id = %s AND version = 1",
                (ward,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT private_fields, private_version FROM proposal WHERE id = %s",
                (entity_id,),
            ).fetchone()
            assert row is not None and row[1] == 1
        assert row is not None and row[0] == envelope
        assert cipher.open_json(row[0], context) == original
        columns = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'proposal' "
            "AND column_name IN ('private_fields', 'private_version', "
            "'resolved_entry', 'resolved_preview')"
        ).fetchall()
        assert len(columns) == 4


def test_empty_private_storage_can_downgrade_and_upgrade_again(
    rollback_database: tuple[str, str],
) -> None:
    url, dsn = rollback_database
    public_note = "合成公开规则说明"
    with psycopg.connect(dsn, autocommit=True) as conn:
        tenant = admin.create_tenant(conn, "合成空私密库医院")
        ward = admin.create_ward(conn, tenant, "W1", "合成空私密库科室")
        user = admin.create_user(conn, tenant, "合成管理者", "head_nurse", [ward])
        conn.execute(
            "INSERT INTO rule_set_version (tenant_id, ward_id, version, rules, note, created_by) "
            "VALUES (%s, %s, 1, '[]', %s, %s)",
            (tenant, ward, public_note, user),
        )
    command.downgrade(migrate.config(url), "0007")
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0007",)
        assert conn.execute("SELECT rules, note FROM rule_set_version").fetchone() == (
            [],
            public_note,
        )
        assert conn.execute(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_schema = 'public' AND column_name = 'private_fields' "
            "AND table_name IN ('rule_set_version', 'proposal')"
        ).fetchone() == (0,)
    migrate.upgrade(url, "0008")
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0008",)
        assert conn.execute("SELECT rules, note FROM rule_set_version").fetchone() == (
            [],
            public_note,
        )
        assert conn.execute(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_schema = 'public' AND column_name = 'private_fields' "
            "AND table_name IN ('rule_set_version', 'proposal')"
        ).fetchone() == (2,)


@pytest.mark.parametrize("entity_type", ["rule_set_version", "proposal"])
def test_downgrade_waits_for_private_writer_then_preserves_its_committed_envelope(
    rollback_database: tuple[str, str], entity_type: str
) -> None:
    """AC-08: a private write committed during downgrade must not lose its only copy."""
    url, dsn = rollback_database
    cipher = PrivacyCipher(active_key_id="synthetic-test", keys={"synthetic-test": os.urandom(32)})
    with psycopg.connect(dsn, autocommit=True) as seed:
        tenant = admin.create_tenant(seed, "合成并发迁移医院")
        ward = admin.create_ward(seed, tenant, "W1", "合成并发迁移科室")
        user = admin.create_user(seed, tenant, "合成管理者", "head_nurse", [ward])
        entity_id = ward if entity_type == "rule_set_version" else uuid.uuid4()
        if entity_type == "rule_set_version":
            seed.execute(
                "INSERT INTO rule_set_version (tenant_id, ward_id, version, rules, created_by) "
                "VALUES (%s, %s, 1, '[]', %s)",
                (tenant, ward, user),
            )
        else:
            session = uuid.uuid4()
            seed.execute(
                "INSERT INTO ai_session (id, tenant_id, ward_id, user_id, dsh_session_id) "
                "VALUES (%s, %s, %s, %s, %s)",
                (session, tenant, ward, user, f"synthetic-{session}"),
            )
            seed.execute(
                "INSERT INTO proposal "
                "(id, tenant_id, ward_id, ai_session_id, kind, target_rule_id, origin, "
                "quote, draft, base_version, preview, expires_at) "
                "VALUES (%s, %s, %s, %s, 'rule.create', 'synthetic-rule', 'interview', "
                "'', '{}', 0, '{}', now() + interval '1 day')",
                (entity_id, tenant, ward, session),
            )

    original = {"reason": "合成并发回滚保护私密内容"}
    context = PrivacyContext(tenant, ward, entity_type, entity_id, "private_fields", 1)
    envelope = cipher.seal_json(original, context)
    with psycopg.connect(dsn) as writer, psycopg.connect(dsn, autocommit=True) as observer:
        if entity_type == "rule_set_version":
            writer.execute(
                "UPDATE rule_set_version SET private_fields = %s "
                "WHERE ward_id = %s AND version = 1",
                (Jsonb(envelope), ward),
            )
        else:
            writer.execute(
                "UPDATE proposal SET private_fields = %s WHERE id = %s",
                (Jsonb(envelope), entity_id),
            )
        with ThreadPoolExecutor(max_workers=1) as pool:
            # A server-side bound also stops the thread if an unexpected lock outlives our writer.
            cfg = migrate.config(url + "?options=-c+statement_timeout=15000")
            downgrade = pool.submit(command.downgrade, cfg, "0007")
            try:
                deadline = monotonic() + 10
                while True:
                    # Observe the real lock wait; an unstarted migration cannot produce a pass.
                    waiting = observer.execute(
                        "SELECT EXISTS (SELECT 1 FROM pg_locks "
                        "WHERE NOT granted AND mode = 'AccessExclusiveLock' "
                        "AND %s = ANY(pg_blocking_pids(pid)))",
                        (writer.info.backend_pid,),
                    ).fetchone()
                    if waiting == (True,):
                        break
                    assert not downgrade.done(), "downgrade finished before waiting for the writer"
                    assert monotonic() < deadline, "downgrade did not reach the real lock wait"
                    sleep(0.01)  # Polling throttle only; it never decides when the writer commits.
            finally:
                writer.commit()
            error = downgrade.exception(timeout=10)

        assert observer.execute("SELECT version_num FROM alembic_version").fetchone() == ("0008",)
        if entity_type == "rule_set_version":
            stored = observer.execute(
                "SELECT private_fields FROM rule_set_version WHERE ward_id = %s AND version = 1",
                (ward,),
            ).fetchone()
        else:
            stored = observer.execute(
                "SELECT private_fields FROM proposal WHERE id = %s", (entity_id,)
            ).fetchone()
        assert stored is not None and stored == (envelope,)
        assert cipher.open_json(stored[0], context) == original
        assert isinstance(error, DBAPIError)
        assert "Private data exists; restore a compatible backup" in str(error)
