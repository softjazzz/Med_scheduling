"""S19 external errors must not become response bodies or business logs."""

from __future__ import annotations

import pytest
from conftest import Api, World, assert_problem
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_ai import app as app
from test_ai import dsh_id, propose, setup_ward, start

from nsched_api.ai.bridge import BridgeError, Conversation, FakeBridge

PRIVATE_DETAIL = "SYNTHETIC_PRIVATE_BRIDGE_DETAIL 合成私密原因 fake-only-credential"


class UnavailableBridge(FakeBridge):
    """The external bridge boundary can fail with arbitrary upstream text."""

    def create(self) -> str:
        raise BridgeError(PRIVATE_DETAIL)

    def conversation(self, session_id: str) -> Conversation:
        raise BridgeError(PRIVATE_DETAIL)

    def prompt(self, session_id: str, request_id: str, text: str, context: str) -> None:
        raise BridgeError(PRIVATE_DETAIL)


@pytest.mark.parametrize("operation", ["create", "read", "confirm"])
def test_bridge_error_is_generic_for_all_public_message_operations(
    app: FastAPI, head: Api, world: World, caplog, operation: str
) -> None:
    """S19 AC-08: upstream errors cannot disclose private text or credentials."""
    ward = setup_ward(head, world)
    session = start(head, ward)
    base = f"{ward.base}/ai/sessions/{session['id']}"
    preview = head.post(base + "/message-previews", {"text": "只发送合成排班指令"})
    assert preview.status_code == 201, preview.text
    app.state.bridge = UnavailableBridge()
    if operation == "create":
        response = head.post(f"{ward.base}/ai/sessions", {})
    elif operation == "read":
        response = head.get(base + "/messages")
    else:
        response = head.post(base + "/messages", {"preview_id": preview.json()["id"]})
    assert_problem(response, 503, "AI_UNAVAILABLE")
    assert "SYNTHETIC_PRIVATE_BRIDGE_DETAIL" not in response.text
    assert "SYNTHETIC_PRIVATE_BRIDGE_DETAIL" not in caplog.text


def test_committed_decision_does_not_log_an_unexpected_external_failure(
    app: FastAPI, client: TestClient, head: Api, world: World, owner, caplog
) -> None:
    """AC-05: the outer wake-up fallback also hides unexpected bridge exception text."""

    class UnexpectedFailureBridge(FakeBridge):
        def prompt(self, session_id: str, request_id: str, text: str, context: str) -> None:
            raise RuntimeError(PRIVATE_DETAIL)

    ward = setup_ward(head, world)
    session = start(head, ward)
    sid = dsh_id(owner, session["id"])
    proposal = propose(client, sid, ward.code_of(2))
    owner.execute("UPDATE ai_session SET last_user_message_at=now() WHERE id=%s", (session["id"],))
    app.state.bridge = UnexpectedFailureBridge()
    response = head.post(
        f"{ward.base}/ai/proposals/{proposal['proposal_id']}/reject", {"reason": "合成业务理由"}
    )
    assert response.status_code == 200 and response.json()["status"] == "rejected"
    assert "SYNTHETIC_PRIVATE_BRIDGE_DETAIL" not in response.text
    assert "SYNTHETIC_PRIVATE_BRIDGE_DETAIL" not in caplog.text
    assert "AI_UNAVAILABLE" in caplog.text
    assert proposal["proposal_id"] in caplog.text
    history = head.get(f"{ward.base}/ai/proposals").json()
    assert next(p for p in history if p["id"] == proposal["proposal_id"])["status"] == "rejected"
