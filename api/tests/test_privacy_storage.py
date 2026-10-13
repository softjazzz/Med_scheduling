"""S19 AC-08: private responses are encrypted, including idempotent copies."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import replace
from typing import Any

import psycopg
from conftest import Api, World, assert_problem
from fastapi import Request
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from nsched_api import admin
from nsched_api.app import create_app
from nsched_api.auth import WriteScope
from nsched_api.db import Conn
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.privacy_crypto import PrivacyCipher, PrivacyContext
from nsched_api.settings import Settings


def test_private_storage_has_separate_envelopes_and_resolved_proposal_fields(
    owner: psycopg.Connection,
) -> None:
    columns = set(
        owner.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' "
            "AND table_name IN ('rule_set_version', 'proposal')"
        ).fetchall()
    )
    assert {
        ("rule_set_version", "private_fields"),
        ("proposal", "private_fields"),
        ("proposal", "private_version"),
        ("proposal", "resolved_entry"),
        ("proposal", "resolved_preview"),
    } <= columns


def test_private_http_response_is_encrypted_in_idempotency_storage_and_replayed(
    app_dsn: str, world: World, owner: psycopg.Connection
) -> None:
    settings = Settings(
        database_dsn=app_dsn,
        privacy_active_key_id="synthetic-test-key",
        privacy_keys={"synthetic-test-key": os.urandom(32)},
    )
    app = create_app(settings)
    external_deliveries: list[dict[str, Any]] = []

    @app.post("/api/v1/wards/{ward_id}/private-echo")
    def private_echo(
        request: Request, scope: WriteScope, key: IdempotencyKey, body: dict[str, Any]
    ):
        def operation(conn: Conn) -> tuple[int, Any]:
            # Fake external delivery boundary: unlike database changes this cannot roll back.
            external_deliveries.append(body)
            return 201, body

        return run_write(request, scope, key, body, operation, private_response=True)

    @app.post("/api/v1/wards/{ward_id}/public-echo")
    def public_echo(request: Request, scope: WriteScope, key: IdempotencyKey, body: dict[str, Any]):
        def operation(conn: Conn) -> tuple[int, Any]:
            return 201, body

        return run_write(request, scope, key, body, operation)

    secret = {"reason": "合成私密内容-仅限业务侧"}
    key = str(uuid.uuid4())
    path = f"/wards/{world.ward}/private-echo"
    with TestClient(app, raise_server_exceptions=False) as client:
        api = Api(client, world.head_token)
        first = api.post(path, secret, key=key)
        assert first.status_code == 201, first.text
        assert first.json() == secret
        replay = api.post(path, secret, key=key)
        assert replay.status_code == 201, replay.text
        assert replay.json() == secret
        assert replay.headers.get("Idempotent-Replayed") == "true"

        app.state.db.privacy = PrivacyCipher()
        assert_problem(api.post(path, secret, key=key), 503, "PRIVACY_KEY_UNAVAILABLE")
        failed_key = str(uuid.uuid4())
        assert_problem(api.post(path, secret, key=failed_key), 503, "PRIVACY_KEY_UNAVAILABLE")
        assert external_deliveries == [secret], "No new operation may run without a sealing key"
        assert owner.execute(
            "SELECT count(*) FROM idempotency_record WHERE user_id = %s AND key = %s",
            (world.head_nurse, failed_key),
        ).fetchone() == (0,)
        ordinary = api.post(f"/wards/{world.ward}/public-echo", {"status": "ordinary"})
        assert ordinary.status_code == 201, ordinary.text
        assert ordinary.json() == {"status": "ordinary"}

        record = owner.execute(
            "SELECT body FROM idempotency_record WHERE user_id = %s AND key = %s",
            (world.head_nurse, key),
        ).fetchone()
        assert record is not None
        assert secret["reason"] not in json.dumps(record[0], ensure_ascii=False)
        assert record[0]["schema"] == "nsched-private/v1"

        # A private endpoint must reject an old/plain or replaced copy, never replay it.
        owner.execute(
            "UPDATE idempotency_record SET body = %s WHERE user_id = %s AND key = %s",
            (Jsonb(secret), world.head_nurse, key),
        )
        app.state.db.privacy = PrivacyCipher(
            active_key_id=settings.privacy_active_key_id, keys=settings.privacy_keys
        )
        failed = api.post(path, secret, key=key)
        assert_problem(failed, 503, "PRIVACY_DATA_UNAVAILABLE")
        assert secret["reason"] not in failed.text


def test_private_request_digest_is_sealed_without_changing_the_replay_contract(
    app_dsn: str, world: World, owner: psycopg.Connection
) -> None:
    """AC-08: database metadata cannot validate a guess about a private request body."""
    old_key = os.urandom(32)
    settings = Settings(
        database_dsn=app_dsn,
        privacy_active_key_id="synthetic-old",
        privacy_keys={"synthetic-old": old_key},
    )
    user = admin.create_user(
        owner, world.tenant, "合成双科室管理者", "head_nurse", [world.ward, world.sibling_ward]
    )
    token = admin.issue_token(owner, user)
    app = create_app(settings)
    operations: list[dict[str, Any]] = []

    @app.api_route("/api/v1/wards/{ward_id}/private-copy", methods=["POST", "PUT"])
    @app.post("/api/v1/wards/{ward_id}/private-copy-other")
    def private_copy(
        request: Request, scope: WriteScope, key: IdempotencyKey, body: dict[str, Any]
    ):
        def operation(conn: Conn) -> tuple[int, Any]:
            operations.append(body)
            return 201, body

        return run_write(request, scope, key, body, operation, private_response=True)

    first_body = {"reason": "合成私密原因甲"}
    second_body = {"reason": "合成私密原因乙"}
    first_key, second_key = str(uuid.uuid4()), str(uuid.uuid4())
    path = f"/wards/{world.ward}/private-copy"
    first_path = path + "?private_reason=synthetic-query-a"
    other_path = path + "-other?private_reason=synthetic-query-a"
    sibling_path = f"/wards/{world.sibling_ward}/private-copy?private_reason=synthetic-query-a"
    # Independent compatibility expectation: this is the already deployed v1 request contract.
    canonical = json.dumps(first_body, sort_keys=True, ensure_ascii=False, default=str)
    expected_digest = hashlib.sha256(f"POST /api/v1{first_path}\n{canonical}".encode()).hexdigest()
    with TestClient(app, raise_server_exceptions=False) as client:
        api = Api(client, token)
        first = api.post(first_path, first_body, key=first_key)
        second = api.post(path + "?private_reason=synthetic-query-b", second_body, key=second_key)
        assert first.status_code == second.status_code == 201
        assert first.json() == first_body and second.json() == second_body
        records = owner.execute(
            "SELECT key, request_hash, body FROM idempotency_record "
            "WHERE user_id = %s ORDER BY key",
            (user,),
        ).fetchall()
        assert len(records) == 2
        # The public marker may depend on method/path, never private query/body or nonce.
        assert records[0][1].startswith("v2:")
        assert records[0][1] == records[1][1]
        stored = next(row for row in records if row[0] == first_key)
        context = PrivacyContext(
            world.tenant, world.ward, "idempotency_record", f"{user}:{first_key}", "body", 2
        )
        initial_cipher = app.state.db.privacy
        private = initial_cipher.open_json(stored[2], context)
        assert set(private) == {"request_hash", "response"}
        assert private["request_hash"] == expected_digest
        assert private["response"] == first_body
        raw = json.dumps(records, ensure_ascii=False)
        assert private["request_hash"] not in raw
        assert first_body["reason"] not in raw and second_body["reason"] not in raw

        # A rotated/decrypt-only keyring can replay old records without rerunning the operation.
        for cipher in (
            PrivacyCipher(
                active_key_id="synthetic-new",
                keys={"synthetic-old": old_key, "synthetic-new": os.urandom(32)},
            ),
            PrivacyCipher(keys={"synthetic-old": old_key}),
        ):
            app.state.db.privacy = cipher
            replay = api.post(first_path, first_body, key=first_key)
            assert replay.status_code == 201 and replay.json() == first_body
            assert replay.headers["Idempotent-Replayed"] == "true"

        mismatches = [
            api.post(first_path, second_body, key=first_key),
            api.post(path + "?private_reason=changed", first_body, key=first_key),
            api.post(other_path, first_body, key=first_key),
            api.put(first_path, first_body, key=first_key),
            api.post(sibling_path, first_body, key=first_key),
        ]
        for mismatch in mismatches:
            assert_problem(mismatch, 422, "IDEMPOTENCY_KEY_REUSED")
        assert operations == [first_body, second_body]

        # Public route identity is checked before decryption, including when keys are unavailable.
        app.state.db.privacy = PrivacyCipher()
        for mismatch in (
            api.post(other_path, first_body, key=first_key),
            api.put(first_path, first_body, key=first_key),
            api.post(sibling_path, first_body, key=first_key),
        ):
            assert_problem(mismatch, 422, "IDEMPOTENCY_KEY_REUSED")

        # Legacy matching requests require explicit maintenance, never silent replay/resealing.
        legacy_context = replace(context, version=expected_digest)
        for legacy_body in (first_body, initial_cipher.seal_json(first_body, legacy_context)):
            owner.execute(
                "UPDATE idempotency_record SET request_hash = %s, body = %s "
                "WHERE user_id = %s AND key = %s",
                (expected_digest, Jsonb(legacy_body), user, first_key),
            )
            assert_problem(
                api.post(first_path, first_body, key=first_key),
                503,
                "PRIVACY_MIGRATION_REQUIRED",
            )
            assert_problem(
                api.post(other_path, first_body, key=first_key),
                422,
                "IDEMPOTENCY_KEY_REUSED",
            )
            assert owner.execute(
                "SELECT request_hash, body FROM idempotency_record WHERE user_id = %s AND key = %s",
                (user, first_key),
            ).fetchone() == (expected_digest, legacy_body)
            assert operations == [first_body, second_body]
