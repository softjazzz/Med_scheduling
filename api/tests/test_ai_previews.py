"""S19 AC-07: an explicit human confirmation is the only model-message entry."""

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest
from conftest import Api, World, assert_problem
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_ai import app, fake, start
from wardkit import small_ward

from nsched_api import admin
from nsched_api.ai.bridge import BridgeError
from nsched_api.domain import message_previews

__all__ = ["app"]


def test_slow_confirmation_leaves_a_single_connection_pool_available_for_business_reads(
    app: FastAPI, head: Api, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    base = f"{ward.base}/ai/sessions/{session['id']}"
    preview = head.post(f"{base}/message-previews", {"text": "请检查夜班公平"}).json()
    app.state.db.pool.resize(1, 1)
    entered, release = Event(), Event()
    prompt = fake(app).prompt

    def slow_prompt(*args) -> None:
        entered.set()
        assert release.wait(15), "test did not release bridge"
        prompt(*args)

    monkeypatch.setattr(fake(app), "prompt", slow_prompt)
    with ThreadPoolExecutor(max_workers=2) as pool:
        sending = pool.submit(head.post, f"{base}/messages", {"preview_id": preview["id"]})
        try:
            assert entered.wait(10)
            reading = pool.submit(head.get, f"{ward.base}/staff")
            # This is a real HTTP business read, completed while transport is
            # still paused, not a pool statistic or observation of a row lock.
            response = reading.result(timeout=2)
            assert response.status_code == 200, response.text
            assert len(response.json()) == len(ward.staff)
            assert not sending.done()
        finally:
            release.set()
        assert sending.result(timeout=20).status_code == 202


def test_direct_message_cannot_bypass_preview(app: FastAPI, head: Api, world: World) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    sent = head.post(
        f"{ward.base}/ai/sessions/{session['id']}/messages",
        {"text": "合成护士1 下周休息"},
    )
    assert_problem(sent, 422, "VALIDATION_FAILED")
    assert all(not conversation.messages for conversation in fake(app).sessions.values())


def test_preview_shows_exact_model_text_without_sending_or_storing_private_plaintext(
    app: FastAPI, head: Api, world: World, owner
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    base = f"{ward.base}/ai/sessions/{session['id']}"
    private = "仅本地的合成健康备注标记"
    payload = {"text": "合成护士1 下周休息", "private_note": private}
    before = datetime.now(UTC)
    preview = head.post(f"{base}/message-previews", payload, key="preview-create")
    assert preview.status_code == 201, preview.text
    body = preview.json()
    assert set(body) == {"id", "model_text", "expires_at"}
    assert body["model_text"] == f"{ward.code_of(1)} 下周休息"
    assert before + timedelta(minutes=10) <= datetime.fromisoformat(body["expires_at"])
    assert datetime.fromisoformat(body["expires_at"]) <= datetime.now(UTC) + timedelta(minutes=10)
    assert head.post(f"{base}/message-previews", payload, key="preview-create").json() == body
    assert head.get(f"{base}/messages").json()["messages"] == []
    assert all(not conversation.messages for conversation in fake(app).sessions.values())
    # Storage is an explicitly agreed S19 seam: both the source and idempotent
    # response copy must be encrypted, not only hidden by an API projection.
    stored = owner.execute("SELECT row_to_json(p) FROM ai_message_preview p").fetchall()
    replay = owner.execute(
        "SELECT body FROM idempotency_record WHERE key = 'preview-create'"
    ).fetchall()
    raw = json.dumps([stored, replay], ensure_ascii=False, default=str)
    assert private not in raw and body["model_text"] not in raw
    assert "合成护士1" not in raw


def test_confirmation_sends_only_the_reviewed_snapshot_once(
    app: FastAPI, head: Api, world: World
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    base = f"{ward.base}/ai/sessions/{session['id']}"
    preview = head.post(
        f"{base}/message-previews",
        {"text": "合成护士1 下周休息", "private_note": "合成健康备注仅本地"},
    ).json()
    assert head.get(f"{base}/messages").json()["messages"] == []
    confirmed = head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="confirm-1")
    assert confirmed.status_code == 202, confirmed.text
    assert confirmed.json() == {"accepted": True}
    assert (
        head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="confirm-1").json()
        == confirmed.json()
    )
    assert (
        head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="confirm-2").json()
        == confirmed.json()
    )
    conversation = next(iter(fake(app).sessions.values()))
    sent = [message.text for message in conversation.messages if message.role == "user"]
    assert sent == [preview["model_text"]]
    raw_model_inputs = json.dumps(
        [sent, fake(app).contexts, fake(app).tool_results], ensure_ascii=False
    )
    assert "合成健康备注仅本地" not in raw_model_inputs
    assert head.get(f"{ward.base}/ai/sessions").json()[0]["title"] == "排班对话"


def test_legacy_conversation_cannot_reuse_its_unreviewed_model_context(
    app: FastAPI, head: Api, world: World, owner
) -> None:
    ward = small_ward(head, world)
    legacy_id = uuid.uuid4()
    old_dsh_id = fake(app).create()
    # Use only the pre-S19 columns, exactly as a preserved pre-migration row.
    owner.execute(
        "INSERT INTO ai_session (id, tenant_id, ward_id, user_id, dsh_session_id) "
        "VALUES (%s, %s, %s, %s, %s)",
        (legacy_id, world.tenant, world.ward, world.head_nurse, old_dsh_id),
    )
    rejected = head.post(
        f"{ward.base}/ai/sessions/{legacy_id}/message-previews", {"text": "继续排班"}
    )
    assert_problem(rejected, 409, "AI_SESSION_PRIVACY_UPGRADE_REQUIRED")
    assert_problem(
        head.post(
            f"{ward.base}/ai/sessions/{legacy_id}/messages", {"preview_id": str(uuid.uuid4())}
        ),
        409,
        "AI_SESSION_PRIVACY_UPGRADE_REQUIRED",
    )
    assert fake(app).sessions[old_dsh_id].messages == []


def test_expired_unconfirmed_preview_cannot_send(
    app: FastAPI, head: Api, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    base = f"{ward.base}/ai/sessions/{session['id']}"
    preview = head.post(f"{base}/message-previews", {"text": "请检查夜班公平"}).json()
    expiry = datetime.fromisoformat(preview["expires_at"])
    monkeypatch.setattr(message_previews, "utc_now", lambda: expiry)
    rejected = head.post(f"{base}/messages", {"preview_id": preview["id"]})
    assert_problem(rejected, 409, "AI_PREVIEW_EXPIRED")
    assert all(not conversation.messages for conversation in fake(app).sessions.values())


def test_preview_is_bound_to_owner_session_and_tenant_and_cannot_replace_text(
    app: FastAPI, client: TestClient, head: Api, nurse: Api, world: World, owner
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    second_session = start(head, ward)
    base = f"{ward.base}/ai/sessions/{session['id']}"
    preview = head.post(f"{base}/message-previews", {"text": "请检查夜班公平"}).json()
    for extra in ({"text": "偷换指令"}, {"confirmed": True}):
        assert_problem(
            head.post(f"{base}/messages", {"preview_id": preview["id"], **extra}),
            422,
            "VALIDATION_FAILED",
        )
    assert_problem(
        head.post(
            f"{ward.base}/ai/sessions/{second_session['id']}/messages",
            {"preview_id": preview["id"]},
        ),
        404,
        "AI_PREVIEW_NOT_FOUND",
    )
    other_user = admin.create_user(
        owner, world.tenant, "合成其他护士长", "head_nurse", [world.ward]
    )
    other = Api(client, admin.issue_token(owner, other_user))
    other_session = start(other, ward)
    assert_problem(
        other.post(f"{base}/message-previews", {"text": "不属于我的会话"}),
        404,
        "AI_SESSION_NOT_FOUND",
    )
    assert_problem(
        other.post(
            f"{ward.base}/ai/sessions/{other_session['id']}/messages",
            {"preview_id": preview["id"]},
        ),
        404,
        "AI_PREVIEW_NOT_FOUND",
    )
    foreign = Api(client, world.foreign_token)
    foreign_session = foreign.post(f"/wards/{world.foreign_ward}/ai/sessions", {}).json()
    assert_problem(
        foreign.post(
            f"/wards/{world.foreign_ward}/ai/sessions/{foreign_session['id']}/messages",
            {"preview_id": preview["id"]},
        ),
        404,
        "AI_PREVIEW_NOT_FOUND",
    )
    assert_problem(
        nurse.post(f"{base}/message-previews", {"text": "无写权限"}), 403, "ROLE_FORBIDDEN"
    )
    assert all(not conversation.messages for conversation in fake(app).sessions.values())


@pytest.mark.parametrize(
    "payload",
    [
        {"text": "   "},
        {"text": "x" * 2001},
        {"text": "排班", "private_note": "x" * 2001},
        {"text": "排班", "confirmed": True},
    ],
)
def test_invalid_preview_is_rejected_before_any_model_call(
    app: FastAPI, head: Api, world: World, payload: dict[str, object]
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    assert_problem(
        head.post(f"{ward.base}/ai/sessions/{session['id']}/message-previews", payload),
        422,
        "VALIDATION_FAILED",
    )
    assert all(not conversation.messages for conversation in fake(app).sessions.values())


@pytest.mark.parametrize("move_owner", [False, True], ids=["session", "owner"])
def test_moving_preview_row_association_invalidates_authenticated_payload(
    app: FastAPI, client: TestClient, head: Api, world: World, owner, move_owner: bool
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    preview = head.post(
        f"{ward.base}/ai/sessions/{session['id']}/message-previews", {"text": "原会话的已审核指令"}
    ).json()
    receiver = head
    receiver_id = world.head_nurse
    if move_owner:
        receiver_id = admin.create_user(
            owner, world.tenant, "合成接收者", "head_nurse", [world.ward]
        )
        receiver = Api(client, admin.issue_token(owner, receiver_id))
        owner.execute(
            "UPDATE ai_session SET user_id = %s WHERE id = %s", (receiver_id, session["id"])
        )
        other_session = session
    else:
        other_session = start(receiver, ward)
    # This is the explicit storage-tampering seam. Application filters alone
    # cannot detect this altered association; authenticated context must do so.
    owner.execute(
        "UPDATE ai_message_preview SET ai_session_id = %s, user_id = %s WHERE id = %s",
        (other_session["id"], receiver_id, preview["id"]),
    )
    response = receiver.post(
        f"{ward.base}/ai/sessions/{other_session['id']}/messages", {"preview_id": preview["id"]}
    )
    assert_problem(response, 503, "PRIVACY_DATA_UNAVAILABLE")
    assert all(not conversation.messages for conversation in fake(app).sessions.values())


def test_concurrent_confirmations_with_different_keys_conflict_then_retry_one_turn(
    app: FastAPI, head: Api, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    base = f"{ward.base}/ai/sessions/{session['id']}"
    preview = head.post(f"{base}/message-previews", {"text": "请检查夜班公平"}).json()
    bridge = fake(app)
    prompt = bridge.prompt
    entered, release = Event(), Event()
    prompt_count = 0

    def blocked_prompt(*args) -> None:
        nonlocal prompt_count
        prompt_count += 1
        entered.set()
        assert release.wait(15), "test did not release the bridge boundary"
        prompt(*args)

    monkeypatch.setattr(bridge, "prompt", blocked_prompt)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(head.post, f"{base}/messages", {"preview_id": preview["id"]}, "first")
        try:
            assert entered.wait(10), "the first confirmation never reached the bridge"
            second = pool.submit(
                head.post, f"{base}/messages", {"preview_id": preview["id"]}, "second"
            )
            assert_problem(second.result(timeout=2), 409, "AI_PREVIEW_SENDING")
            assert not first.done(), "transport must remain paused until the conflict is observed"
            assert prompt_count == 1
        finally:
            release.set()
        assert first.result(timeout=20).status_code == 202
    retry = head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="second")
    assert retry.status_code == 202, retry.text
    assert prompt_count == 1
    users = [
        message.text
        for conversation in bridge.sessions.values()
        for message in conversation.messages
        if message.role == "user"
    ]
    assert users == [preview["model_text"]]


def test_uncertain_bridge_failure_retries_the_identical_request_without_another_turn(
    app: FastAPI, head: Api, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    base = f"{ward.base}/ai/sessions/{session['id']}"
    preview = head.post(f"{base}/message-previews", {"text": "请检查夜班公平"}).json()
    bridge = fake(app)
    prompt = bridge.prompt
    request_ids = []

    def lost_acknowledgement(sid: str, request_id: str, text: str, context: str) -> None:
        request_ids.append(request_id)
        prompt(sid, request_id, text, context)
        if len(request_ids) == 1:
            raise BridgeError("synthetic acknowledgement lost after acceptance")

    monkeypatch.setattr(bridge, "prompt", lost_acknowledgement)
    first = head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="uncertain")
    assert_problem(first, 503, "AI_UNAVAILABLE")
    retry = head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="retry-new-key")
    assert retry.status_code == 202, retry.text
    assert len(request_ids) == 2 and request_ids[0] == request_ids[1]
    users = [
        message.text
        for conversation in bridge.sessions.values()
        for message in conversation.messages
        if message.role == "user"
    ]
    assert users == [preview["model_text"]]
