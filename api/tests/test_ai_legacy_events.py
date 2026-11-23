"""S19 AC-07: retained legacy conversations must never be woken again."""

from __future__ import annotations

import pytest
from conftest import Api, World, privacy_settings
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_ai import TOKEN, draft, dsh_id, fake, propose, start, tool
from wardkit import small_ward

from nsched_api.ai.bridge import BridgeError
from nsched_api.ai.gateway import deliver_events, deliver_for_proposal
from nsched_api.app import create_app
from nsched_api.ids import uuid7
from nsched_api.worker import Worker


@pytest.fixture
def app(app_dsn: str) -> FastAPI:
    return create_app(privacy_settings(app_dsn, bridge_url="fake", bridge_token=TOKEN))


@pytest.mark.parametrize("delivery", ["immediate", "worker"])
def test_deciding_legacy_proposal_does_not_wake_its_old_conversation(
    app: FastAPI, client: TestClient, head: Api, world: World, owner, monkeypatch, delivery: str
) -> None:
    ward = small_ward(head, world)
    bridge = fake(app)
    session = start(head, ward)
    sid = dsh_id(owner, session["id"])
    proposal = propose(client, sid, ward.code_of(0))
    # Retained conversation and proposal were created before the privacy upgrade.
    owner.execute(
        "UPDATE ai_session SET privacy_version = 0, last_user_message_at = now() WHERE id = %s",
        (session["id"],),
    )
    with monkeypatch.context() as patch:
        if delivery == "worker":
            patch.setattr(app.state, "bridge", None)
        response = head.post(f"{ward.base}/ai/proposals/{proposal['proposal_id']}/reject", {})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "rejected"
    if delivery == "worker":
        assert owner.execute("SELECT suppressed_at, attempts FROM ai_event").fetchone() == (None, 0)
        assert deliver_events(app.state.db, bridge) == 0
    assert bridge.sessions[sid].messages == []
    assert bridge.contexts[sid] == []
    event = owner.execute(
        "SELECT delivered_at, suppressed_at, last_error, attempts FROM ai_event "
        "WHERE proposal_id = %s",
        (proposal["proposal_id"],),
    ).fetchone()
    assert event is not None
    assert event[0] is None and event[1] is not None
    assert event[2] == "AI_SESSION_PRIVACY_UPGRADE_REQUIRED"
    owner.execute("UPDATE ai_event SET next_attempt_at = now()")
    assert (
        deliver_for_proposal(
            app.state.db, bridge, world.tenant, world.ward, proposal["proposal_id"]
        )
        == 0
    )
    assert deliver_events(app.state.db, bridge) == 0
    assert owner.execute("SELECT attempts FROM ai_event").fetchone()[0] == event[3]
    assert head.get(f"{ward.base}/ai/sessions/{session['id']}/messages").status_code == 200


@pytest.mark.parametrize("name", ["propose_rule_change", "ward_profile_get"])
def test_legacy_tool_callback_cannot_read_context_or_create_proposal(
    app: FastAPI, client: TestClient, head: Api, world: World, owner, name: str
) -> None:
    ward = small_ward(head, world)
    sid = fake(app).create()
    # Old-schema INSERT proves absence of an explicit new-protocol marker is denied.
    owner.execute(
        "INSERT INTO ai_session (id, tenant_id, ward_id, user_id, dsh_session_id) "
        "VALUES (%s, %s, %s, %s, %s)",
        (uuid7(), world.tenant, world.ward, world.head_nurse, sid),
    )
    before_version = head.get(f"{ward.base}/rule-set").json()["version"]
    response = tool(
        client,
        sid,
        name,
        {"kind": "rule.create", "entry": draft(ward.code_of(0)), "quote": "合成旧文本"}
        if name == "propose_rule_change"
        else {},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "error", response.text
    assert response.json()["error"]["code"] == "AI_SESSION_PRIVACY_UPGRADE_REQUIRED"
    assert "合成旧文本" not in response.text
    assert response.json()["items"] == []
    assert owner.execute("SELECT count(*) FROM proposal").fetchone()[0] == 0
    assert owner.execute("SELECT count(*) FROM ai_event").fetchone()[0] == 0
    assert head.get(f"{ward.base}/rule-set").json()["version"] == before_version


def test_delivery_error_keeps_external_details_out_of_logs_and_storage(
    app: FastAPI, client: TestClient, head: Api, world: World, owner, monkeypatch, caplog
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    sid = dsh_id(owner, session["id"])
    bridge = fake(app)
    proposal = propose(client, sid, ward.code_of(0))
    owner.execute(
        "UPDATE ai_session SET last_user_message_at = now() WHERE id = %s", (session["id"],)
    )
    marker = "合成外部错误隐私标记 /internal?credential=synthetic-error"

    def unavailable(*args, **kwargs):
        raise BridgeError(marker)

    monkeypatch.setattr(bridge, "prompt", unavailable)
    response = head.post(f"{ward.base}/ai/proposals/{proposal['proposal_id']}/reject", {})
    assert response.status_code == 200, response.text
    assert marker not in caplog.text
    row = owner.execute("SELECT delivered_at, last_error FROM ai_event").fetchone()
    assert row is not None and row[0] is None
    assert row[1] == "AI_UNAVAILABLE"


def test_confirmed_new_conversation_still_receives_its_decision_once(
    app: FastAPI, client: TestClient, head: Api, world: World, owner
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    sid = dsh_id(owner, session["id"])
    bridge = fake(app)
    assert owner.execute(
        "SELECT privacy_version FROM ai_session WHERE id = %s", (session["id"],)
    ).fetchone() == (1,)
    preview = head.post(
        f"{ward.base}/ai/sessions/{session['id']}/message-previews", {"text": "合成排班咨询"}
    )
    assert preview.status_code == 201, preview.text
    confirmed = head.post(
        f"{ward.base}/ai/sessions/{session['id']}/messages", {"preview_id": preview.json()["id"]}
    )
    assert confirmed.status_code == 202, confirmed.text
    assert len(bridge.sessions[sid].messages) == 2
    proposal = propose(client, sid, ward.code_of(0))
    response = head.post(f"{ward.base}/ai/proposals/{proposal['proposal_id']}/reject", {})
    assert response.status_code == 200, response.text
    assert len(bridge.sessions[sid].messages) == 4
    assert owner.execute(
        "SELECT delivered_at IS NOT NULL, suppressed_at, last_error, attempts FROM ai_event"
    ).fetchone() == (True, None, None, 1)
    owner.execute("UPDATE ai_event SET next_attempt_at = now()")
    assert deliver_events(app.state.db, bridge) == 0
    assert (
        deliver_for_proposal(
            app.state.db, bridge, world.tenant, world.ward, proposal["proposal_id"]
        )
        == 0
    )
    assert len(bridge.sessions[sid].messages) == 4


def test_worker_unexpected_delivery_error_is_private_and_remains_retryable(
    app: FastAPI, client: TestClient, head: Api, world: World, owner, monkeypatch, caplog
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    sid = dsh_id(owner, session["id"])
    bridge = fake(app)
    proposal = propose(client, sid, ward.code_of(0))
    owner.execute(
        "UPDATE ai_session SET last_user_message_at = now() WHERE id = %s", (session["id"],)
    )
    with monkeypatch.context() as patch:
        patch.setattr(app.state, "bridge", None)
        rejected = head.post(f"{ward.base}/ai/proposals/{proposal['proposal_id']}/reject", {})
    assert rejected.status_code == 200, rejected.text
    marker = "合成worker异常私密内容 /synthetic-internal?credential=synthetic-error"

    def unavailable(*args, **kwargs):
        raise RuntimeError(marker)

    worker = Worker(app.state.db, bridge=bridge)
    with monkeypatch.context() as patch:
        patch.setattr(bridge, "prompt", unavailable)
        assert worker.deliver() == 0
    assert marker not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
    assert owner.execute(
        "SELECT delivered_at, suppressed_at, last_error, attempts FROM ai_event"
    ).fetchone() == (None, None, None, 1)
    owner.execute("UPDATE ai_event SET next_attempt_at = now()")
    assert worker.deliver() == 1
    assert len(bridge.sessions[sid].messages) == 2
    assert owner.execute(
        "SELECT delivered_at IS NOT NULL, last_error, attempts FROM ai_event"
    ).fetchone() == (True, None, 2)
