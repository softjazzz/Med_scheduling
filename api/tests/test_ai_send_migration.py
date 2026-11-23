"""S19 AC-11: additive upgrades and guarded rollback of dispatch recovery."""

import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from time import monotonic

import psycopg
from alembic import command
from psycopg.types.json import Jsonb
from sqlalchemy.exc import DBAPIError
from test_ai_event_migration import event_database

from nsched_api import admin, migrate
from nsched_api.privacy_crypto import PrivacyCipher, PrivacyContext

__all__ = ["event_database"]


def seed_preview(
    conn: psycopg.Connection, *, confirmed: bool = False
) -> tuple[uuid.UUID, dict, dict]:
    tenant = admin.create_tenant(conn, "合成发送升级医院")
    ward = admin.create_ward(conn, tenant, "W1", "合成升级科室")
    user = admin.create_user(conn, tenant, "合成管理者", "head_nurse", [ward])
    session, preview = uuid.uuid4(), uuid.uuid4()
    conn.execute(
        "INSERT INTO ai_session (id, tenant_id, ward_id, user_id, dsh_session_id, privacy_version) "
        "VALUES (%s, %s, %s, %s, %s, 1)",
        (session, tenant, ward, user, f"synthetic-{session}"),
    )
    cipher = PrivacyCipher(active_key_id="synthetic", keys={"synthetic": os.urandom(32)})
    context = PrivacyContext(
        tenant, ward, "ai_message_preview", preview, "payload", f"v1:session={session}:user={user}"
    )
    payload = cipher.seal_json(
        {"model_text": "合成已审核指令", "private_note": "合成私密备注"}, context
    )
    dispatch = cipher.seal_json(
        {"model_text": "合成已审核指令", "context": "合成代号化上下文"},
        replace(context, field="dispatch_payload"),
    )
    conn.execute(
        "INSERT INTO ai_message_preview "
        "(id, tenant_id, ward_id, user_id, ai_session_id, payload, expires_at, confirmed_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, now() - interval '1 day', "
        "CASE WHEN %s THEN now() - interval '2 days' ELSE NULL END)",
        (preview, tenant, ward, user, session, Jsonb(payload), confirmed),
    )
    return preview, payload, dispatch


def test_upgrade_preserves_old_previews_and_downgrade_without_dispatches_is_lossless(
    event_database: tuple[str, str, str],
) -> None:
    url, dsn, _ = event_database
    with psycopg.connect(dsn, autocommit=True) as conn:
        pending, pending_payload, _ = seed_preview(conn)
        accepted, accepted_payload, _ = seed_preview(conn, confirmed=True)
        before = conn.execute("SELECT * FROM ai_message_preview ORDER BY id").fetchall()
    migrate.upgrade(url, "0011")
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            "SELECT id, payload, confirmed_at, send_started_at, dispatch_payload, claim_token, "
            "claim_until FROM ai_message_preview ORDER BY id"
        ).fetchall()
        assert len(rows) == 2
        by_id = {row[0]: row for row in rows}
        assert by_id[pending][1:3] == (pending_payload, None)
        assert by_id[accepted][1] == accepted_payload and by_id[accepted][2] is not None
        assert all(row[3:] == (None, None, None, None) for row in rows)
    command.downgrade(migrate.config(url), "0010")
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT * FROM ai_message_preview ORDER BY id").fetchall() == before
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0010",)


def test_downgrade_waits_for_dispatch_writer_then_preserves_recovery_state(
    event_database: tuple[str, str, str],
) -> None:
    url, dsn, _ = event_database
    migrate.upgrade(url, "0011")
    with psycopg.connect(dsn, autocommit=True) as conn:
        preview, payload, dispatch = seed_preview(conn)
    token = uuid.uuid4()
    with psycopg.connect(dsn) as writer, psycopg.connect(dsn, autocommit=True) as observer:
        writer.execute(
            "UPDATE ai_message_preview SET send_started_at = now(), dispatch_payload = %s, "
            "claim_token = %s, claim_until = now() + interval '60 seconds' WHERE id = %s",
            (Jsonb(dispatch), token, preview),
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            cfg = migrate.config(url + "?options=-c+statement_timeout=15000")
            downgrade = pool.submit(command.downgrade, cfg, "0010")
            try:
                deadline = monotonic() + 10
                while True:
                    waiting = observer.execute(
                        "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted "
                        "AND mode = 'AccessExclusiveLock' "
                        "AND relation = 'ai_message_preview'::regclass "
                        "AND %s = ANY(pg_blocking_pids(pid)))",
                        (writer.info.backend_pid,),
                    ).fetchone()
                    if waiting == (True,):
                        break
                    assert not downgrade.done(), "downgrade did not wait for the dispatch writer"
                    assert monotonic() < deadline
                    Event().wait(0.01)
            finally:
                writer.commit()
            error = downgrade.exception(timeout=20)
        assert isinstance(error, DBAPIError)
        assert isinstance(error.orig, psycopg.Error) and error.orig.sqlstate == "P0001"
        assert "Preview dispatches exist; restore a compatible backup" in str(error)
        assert observer.execute("SELECT version_num FROM alembic_version").fetchone() == ("0011",)
        assert observer.execute(
            "SELECT payload, dispatch_payload, claim_token FROM ai_message_preview WHERE id = %s",
            (preview,),
        ).fetchone() == (payload, dispatch, token)
