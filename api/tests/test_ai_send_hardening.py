"""S19 AC-11: public confirmation under transport/persistence failures."""

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event, Lock

import pytest
from conftest import Api, World, assert_problem
from fastapi import FastAPI
from psycopg import sql
from test_ai import app, fake, start
from wardkit import small_ward

from nsched_api.ai.bridge import BridgeError
from nsched_api.domain import message_previews

__all__ = ["app"]


def test_bridge_failure_stays_sanitized_when_releasing_the_claim_also_fails(
    app: FastAPI, head: Api, world: World, owner, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    base = f"{ward.base}/ai/sessions/{session['id']}"
    preview = head.post(f"{base}/message-previews", {"text": "请检查夜班公平"}).json()
    secret = "synthetic-private-bridge-credential-must-not-be-logged"

    def unavailable(*args) -> None:
        raise BridgeError(secret)

    monkeypatch.setattr(fake(app), "prompt", unavailable)
    function = sql.Identifier(f"synthetic_release_failure_{uuid.uuid4().hex}")
    owner.execute(
        sql.SQL("""
            CREATE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.claim_token IS NULL AND OLD.claim_token IS NOT NULL THEN
                    RAISE EXCEPTION 'synthetic persistence unavailable';
                END IF;
                RETURN NEW;
            END $$
        """).format(function)
    )
    owner.execute(
        sql.SQL(
            "CREATE TRIGGER synthetic_release_failure BEFORE UPDATE ON ai_message_preview "
            "FOR EACH ROW EXECUTE FUNCTION {}()"
        ).format(function)
    )
    try:
        response = head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="release-fail")
    finally:
        owner.execute(sql.SQL("DROP FUNCTION {}() CASCADE").format(function))
    assert_problem(response, 503, "AI_UNAVAILABLE")
    assert secret not in response.text
    assert secret not in caplog.text
    assert all(not conversation.messages for conversation in fake(app).sessions.values())


def test_receipt_commit_failure_recovers_the_same_dispatch_after_lease_and_preview_expire(
    app: FastAPI, head: Api, world: World, owner, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    base = f"{ward.base}/ai/sessions/{session['id']}"
    private = "synthetic-private-note-never-dispatched"
    preview = head.post(
        f"{base}/message-previews", {"text": "请检查夜班公平", "private_note": private}
    ).json()
    prompt = fake(app).prompt
    attempts = []

    def received(*args) -> None:
        attempts.append(args)
        prompt(*args)

    monkeypatch.setattr(fake(app), "prompt", received)
    function = sql.Identifier(f"synthetic_commit_failure_{uuid.uuid4().hex}")
    owner.execute(
        sql.SQL("""
            CREATE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.confirmed_at IS NOT NULL AND OLD.confirmed_at IS NULL THEN
                    RAISE EXCEPTION 'synthetic receipt commit unavailable';
                END IF;
                RETURN NEW;
            END $$
        """).format(function)
    )
    owner.execute(
        sql.SQL(
            "CREATE CONSTRAINT TRIGGER synthetic_commit_failure "
            "AFTER UPDATE ON ai_message_preview DEFERRABLE INITIALLY DEFERRED "
            "FOR EACH ROW EXECUTE FUNCTION {}()"
        ).format(function)
    )
    try:
        response = head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="commit-fail")
    finally:
        owner.execute(sql.SQL("DROP FUNCTION {}() CASCADE").format(function))
    assert_problem(response, 503, "AI_SEND_STATE_UNAVAILABLE")
    assert "synthetic receipt commit unavailable" not in response.text + caplog.text
    assert_problem(
        head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="commit-fail"),
        409,
        "AI_PREVIEW_SENDING",
    )
    assert len(attempts) == 1
    # Public configuration changes would produce a different context if the
    # recovery rebuilt it. The original confirmed dispatch must be replayed.
    added = head.post(f"{ward.base}/staff", {"employee_no": "RECOVERY", "name": "合成恢复人员"})
    assert added.status_code == 201, added.text
    later = datetime.fromisoformat(preview["expires_at"]) + timedelta(seconds=1)
    monkeypatch.setattr(message_previews, "utc_now", lambda: later)
    retry = head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="commit-fail")
    assert retry.status_code == 202, retry.text
    assert "Idempotent-Replayed" not in retry.headers
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert attempts[0][1] == f"user_preview_{preview['id']}"
    assert private not in str(attempts)
    users = [m.text for c in fake(app).sessions.values() for m in c.messages if m.role == "user"]
    assert users == [preview["model_text"]]
    replayed = head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="commit-fail")
    assert replayed.status_code == 202
    assert replayed.headers["Idempotent-Replayed"] == "true"
    assert len(attempts) == 2


def test_preexisting_confirmed_preview_never_dispatches_again(
    app: FastAPI, head: Api, world: World, owner
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    base = f"{ward.base}/ai/sessions/{session['id']}"
    preview = head.post(f"{base}/message-previews", {"text": "合成旧版已确认预览"}).json()
    # Represents a 0010 accepted row: no dispatch/claim columns were populated.
    owner.execute(
        "UPDATE ai_message_preview SET confirmed_at = now() - interval '2 days', "
        "expires_at = now() - interval '1 day' WHERE id = %s",
        (preview["id"],),
    )
    response = head.post(f"{base}/messages", {"preview_id": preview["id"]})
    assert response.status_code == 202, response.text
    assert all(not conversation.messages for conversation in fake(app).sessions.values())


def test_tampered_dispatch_snapshot_is_rejected_before_transport_retry(
    app: FastAPI, head: Api, world: World, owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    base = f"{ward.base}/ai/sessions/{session['id']}"
    private = "synthetic-private-note-not-in-dispatch"
    preview = head.post(
        f"{base}/message-previews", {"text": "请检查夜班公平", "private_note": private}
    ).json()
    attempts = []

    def failed_transport(*args) -> None:
        attempts.append(args)
        raise BridgeError("synthetic transport failure")

    monkeypatch.setattr(fake(app), "prompt", failed_transport)
    assert_problem(
        head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="tamper-retry"),
        503,
        "AI_UNAVAILABLE",
    )
    stored = owner.execute(
        "SELECT row_to_json(p) FROM ai_message_preview p WHERE id = %s", (preview["id"],)
    ).fetchone()
    assert stored is not None
    raw = json.dumps(stored, ensure_ascii=False, default=str)
    assert private not in raw and preview["model_text"] not in raw
    assert private not in str(attempts)
    owner.execute(
        "UPDATE ai_message_preview SET dispatch_payload = "
        "jsonb_set(dispatch_payload, '{ciphertext}', to_jsonb('invalid'::text)) WHERE id = %s",
        (preview["id"],),
    )
    assert_problem(
        head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="tamper-retry"),
        503,
        "PRIVACY_DATA_UNAVAILABLE",
    )
    assert len(attempts) == 1


def test_claim_commit_failure_never_calls_bridge_and_allows_an_original_key_retry(
    app: FastAPI, head: Api, world: World, owner
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    base = f"{ward.base}/ai/sessions/{session['id']}"
    preview = head.post(f"{base}/message-previews", {"text": "请检查夜班公平"}).json()
    function = sql.Identifier(f"synthetic_claim_failure_{uuid.uuid4().hex}")
    owner.execute(
        sql.SQL("""
            CREATE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.send_started_at IS NOT NULL AND OLD.send_started_at IS NULL THEN
                    RAISE EXCEPTION 'synthetic claim commit unavailable';
                END IF;
                RETURN NEW;
            END $$
        """).format(function)
    )
    owner.execute(
        sql.SQL(
            "CREATE CONSTRAINT TRIGGER synthetic_claim_failure "
            "AFTER UPDATE ON ai_message_preview DEFERRABLE INITIALLY DEFERRED "
            "FOR EACH ROW EXECUTE FUNCTION {}()"
        ).format(function)
    )
    try:
        response = head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="claim-fail")
    finally:
        owner.execute(sql.SQL("DROP FUNCTION {}() CASCADE").format(function))
    assert_problem(response, 503, "AI_SEND_STATE_UNAVAILABLE")
    assert all(not conversation.messages for conversation in fake(app).sessions.values())
    retried = head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="claim-fail")
    assert retried.status_code == 202, retried.text
    users = [m.text for c in fake(app).sessions.values() for m in c.messages if m.role == "user"]
    assert users == [preview["model_text"]]
    replayed = head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="claim-fail")
    assert replayed.status_code == 202
    assert replayed.headers["Idempotent-Replayed"] == "true"


@pytest.mark.parametrize("old_failure", [False, True], ids=["old-receipt", "old-failure"])
def test_expired_claim_cannot_complete_or_release_a_new_senders_claim(
    app: FastAPI, head: Api, world: World, monkeypatch: pytest.MonkeyPatch, old_failure: bool
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    base = f"{ward.base}/ai/sessions/{session['id']}"
    preview = head.post(f"{base}/message-previews", {"text": "请检查夜班公平"}).json()
    first_entered, first_release = Event(), Event()
    next_entered, next_release = Event(), Event()
    attempts = []
    lock = Lock()
    prompt = fake(app).prompt

    def slow_receipt(*args) -> None:
        with lock:
            attempts.append(args)
            index = len(attempts)
        prompt(*args)
        if index == 1:
            first_entered.set()
            assert first_release.wait(15)
            if old_failure:
                raise BridgeError("synthetic lost receipt from expired sender")
        else:
            next_entered.set()
            assert next_release.wait(15)

    monkeypatch.setattr(fake(app), "prompt", slow_receipt)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(head.post, f"{base}/messages", {"preview_id": preview["id"]}, "first")
        try:
            assert first_entered.wait(10)
            later = datetime.fromisoformat(preview["expires_at"]) + timedelta(seconds=1)
            monkeypatch.setattr(message_previews, "utc_now", lambda: later)
            next_send = pool.submit(
                head.post, f"{base}/messages", {"preview_id": preview["id"]}, "first"
            )
            assert next_entered.wait(10)
            first_release.set()
            assert_problem(
                first.result(timeout=3),
                503 if old_failure else 409,
                "AI_UNAVAILABLE" if old_failure else "AI_PREVIEW_SENDING",
            )
            # An old sender cannot erase the new claim or publish its receipt.
            assert_problem(
                head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="third"),
                409,
                "AI_PREVIEW_SENDING",
            )
        finally:
            first_release.set()
            next_release.set()
        assert next_send.result(timeout=20).status_code == 202
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert (
        head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="first").status_code == 202
    )
    assert len(attempts) == 2
    users = [m.text for c in fake(app).sessions.values() for m in c.messages if m.role == "user"]
    assert users == [preview["model_text"]]


def test_reserved_key_rejects_different_requests_before_external_side_effects(
    app: FastAPI, head: Api, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    base = f"{ward.base}/ai/sessions/{session['id']}"
    preview = head.post(f"{base}/message-previews", {"text": "请检查夜班公平"}).json()
    other = head.post(
        f"{base}/message-previews", {"text": "请检查周末公平"}, key="ordinary-key"
    ).json()
    entered, release = Event(), Event()
    attempts = []
    prompt = fake(app).prompt

    def paused(*args) -> None:
        attempts.append(args)
        entered.set()
        assert release.wait(15)
        raise BridgeError("synthetic failure before acceptance")

    monkeypatch.setattr(fake(app), "prompt", paused)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(
            head.post, f"{base}/messages", {"preview_id": preview["id"]}, "reserved"
        )
        try:
            assert entered.wait(10)
            assert_problem(
                head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="reserved"),
                409,
                "AI_PREVIEW_SENDING",
            )
            assert_problem(
                head.post(f"{base}/messages", {"preview_id": other["id"]}, key="reserved"),
                422,
                "IDEMPOTENCY_KEY_REUSED",
            )
            assert_problem(
                head.post(f"{ward.base}/ai/sessions", {}, key="reserved"),
                422,
                "IDEMPOTENCY_KEY_REUSED",
            )
        finally:
            release.set()
        assert_problem(first.result(timeout=20), 503, "AI_UNAVAILABLE")
    assert len(attempts) == 1
    assert len(fake(app).sessions) == 1
    assert_problem(
        head.post(f"{base}/messages", {"preview_id": other["id"]}, key="reserved"),
        422,
        "IDEMPOTENCY_KEY_REUSED",
    )
    monkeypatch.setattr(fake(app), "prompt", prompt)
    assert (
        head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="reserved").status_code
        == 202
    )
    # A key belonging to an ordinary write must also reject a send, before prompt.
    assert_problem(
        head.post(f"{base}/messages", {"preview_id": other["id"]}, key="ordinary-key"),
        422,
        "IDEMPOTENCY_KEY_REUSED",
    )
    users = [m.text for c in fake(app).sessions.values() for m in c.messages if m.role == "user"]
    assert users == [preview["model_text"]]
