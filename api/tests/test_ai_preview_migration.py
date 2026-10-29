"""S19 AC-08: rollback cannot race away a just-committed private preview."""

import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic

import psycopg
from alembic import command
from psycopg.types.json import Jsonb
from sqlalchemy.exc import DBAPIError
from test_privacy_migration import rollback_database

from nsched_api import admin, migrate
from nsched_api.privacy_crypto import PrivacyCipher, PrivacyContext

__all__ = ["rollback_database"]


def test_downgrade_cannot_drop_a_concurrently_committed_preview(
    rollback_database: tuple[str, str],
) -> None:
    url, dsn = rollback_database
    migrate.upgrade(url, "0009")
    with psycopg.connect(dsn, autocommit=True) as seed:
        tenant = admin.create_tenant(seed, "合成预览回滚医院")
        ward = admin.create_ward(seed, tenant, "W1", "合成预览回滚科室")
        user = admin.create_user(seed, tenant, "合成管理者", "head_nurse", [ward])
        session = uuid.uuid4()
        seed.execute(
            "INSERT INTO ai_session "
            "(id, tenant_id, ward_id, user_id, dsh_session_id, privacy_version) "
            "VALUES (%s, %s, %s, %s, %s, 1)",
            (session, tenant, ward, user, f"synthetic-{session}"),
        )
    preview = uuid.uuid4()
    cipher = PrivacyCipher(active_key_id="synthetic", keys={"synthetic": os.urandom(32)})
    context = PrivacyContext(tenant, ward, "ai_message_preview", preview, "payload", 1)
    original = {"model_text": "合成排班指令", "private_note": "合成回滚保护私密备注"}
    envelope = cipher.seal_json(original, context)
    with psycopg.connect(dsn) as writer, psycopg.connect(dsn, autocommit=True) as observer:
        writer.execute(
            "INSERT INTO ai_message_preview "
            "(id, tenant_id, ward_id, user_id, ai_session_id, payload, expires_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, now() + interval '10 minutes')",
            (preview, tenant, ward, user, session, Jsonb(envelope)),
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            downgrade = pool.submit(
                command.downgrade,
                migrate.config(url + "?options=-c+statement_timeout=15000"),
                "0008",
            )
            try:
                deadline = monotonic() + 10
                while True:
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
                    Event().wait(0.01)  # throttle only; actual lock state controls commit
            finally:
                writer.commit()
            error = downgrade.exception(timeout=20)
        assert observer.execute("SELECT version_num FROM alembic_version").fetchone() == ("0009",)
        stored = observer.execute(
            "SELECT payload FROM ai_message_preview WHERE id = %s", (preview,)
        ).fetchone()
        assert stored is not None
        assert stored == (envelope,)
        assert cipher.open_json(stored[0], context) == original
        assert isinstance(error, DBAPIError)
        assert "Private previews exist; restore a compatible backup" in str(error)
