"""S19 privacy boundary regressions; all people and causes are synthetic."""

from __future__ import annotations

import json

import pytest
from conftest import Api, World
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_ai import app as app
from test_ai import dsh_id, err, fake, names_of, ok, setup_ward, start, tool
from wardkit import entry, small_ward


@pytest.mark.parametrize(
    "status", ["pending", "accepted", "accepted_modified", "rejected", "stale", "expired"]
)
def test_nurse_cannot_read_sensitive_proposal_when_reason_is_empty(
    client: TestClient, head: Api, nurse: Api, world: World, owner, status: str
) -> None:
    """AC-05: the flag protects quote/label/readback even without a reason."""
    ward = setup_ward(head, world)
    sid = dsh_id(owner, start(head, ward)["id"])
    secret = "合成私密病情甲"
    proposal = ok(
        tool(
            client,
            sid,
            "propose_rule_change",
            {
                "kind": "rule.create",
                "entry": entry(
                    "private-quote",
                    "T02",
                    {"shifts": {"codes": ["A"]}, "min": 1},
                    label=f"{secret}相关安排",
                    meta={"reason_sensitive": True, "reason": None},
                ),
                "quote": f"因{secret}提出",
            },
        )
    )[0]
    # Set the read fixture's lifecycle state; the transitions have separate HTTP tests.
    owner.execute("UPDATE proposal SET status=%s WHERE id=%s", (status, proposal["proposal_id"]))
    url = f"{ward.base}/ai/proposals"
    mine = head.get(url)
    assert mine.status_code == 200 and secret in mine.text
    response = nurse.get(url)
    assert response.status_code == 200
    assert secret not in response.text
    card = next(item for item in response.json() if item["id"] == proposal["proposal_id"])
    assert card["status"] == status
    assert card["quote"] is None
    assert card["draft"]["meta"]["quote"] is None
    assert card["draft"]["meta"]["reason"] == "个人原因"


def test_model_tools_and_wakeups_do_not_repeat_private_explanations(
    app: FastAPI, client: TestClient, head: Api, nurse: Api, world: World, owner
) -> None:
    """AC-05: every model channel omits free-text explanations, even when unflagged."""
    ward = setup_ward(head, world)
    session = start(head, ward)
    sid = dsh_id(owner, session["id"])
    secret = "合成私密治疗乙"
    proposed = tool(
        client,
        sid,
        "propose_rule_change",
        {
            "kind": "rule.create",
            "entry": entry(
                "private-model",
                "T02",
                {"shifts": {"codes": ["A"]}, "min": 1},
                label=f"{secret}相关安排",
                meta={"reason": secret},
            ),
            "quote": f"因{secret}提出",
        },
    )
    pid = ok(proposed)[0]["proposal_id"]
    assert secret not in proposed.text
    # Simulate a recently active conversation to exercise the real event delivery boundary.
    owner.execute("UPDATE ai_session SET last_user_message_at=now() WHERE id=%s", (session["id"],))
    rejected = head.post(f"{ward.base}/ai/proposals/{pid}/reject", {"reason": secret})
    assert rejected.status_code == 200 and rejected.json()["decision_reason"] == secret
    model_status = tool(client, sid, "proposal_status", {"proposal_id": pid})
    assert ok(model_status)[0]["decision_reason"] is None
    assert secret not in model_status.text
    bridge = fake(app)
    assert bridge.sessions[sid].messages  # a real wake-up reached the fake boundary
    emitted = json.dumps(
        {
            "messages": [m.text for m in bridge.sessions[sid].messages],
            "contexts": bridge.contexts[sid],
        },
        ensure_ascii=False,
    )
    assert secret not in emitted
    nurse_view = nurse.get(f"{ward.base}/ai/proposals").json()
    assert next(p for p in nurse_view if p["id"] == pid)["decision_reason"] is None


def test_staff_lookup_accepts_only_code_candidates_from_an_ambiguous_message(
    client: TestClient, head: Api, world: World, owner
) -> None:
    """AC-06: a shared address yields a usable candidate marker, without the name."""
    ward = setup_ward(head, world)
    sid = dsh_id(owner, start(head, ward)["id"])
    marker = names_of(ward).outbound("小合")
    assert "小合" not in marker and len(marker) > 40  # eight candidates must not be truncated
    response = tool(client, sid, "staff_lookup", {"alias": marker})
    assert [p["code"] for p in ok(response)] == [s["code"] for s in ward.staff]
    assert names_of(ward).leaks(response.text) == []


def test_large_archived_name_group_can_be_previewed_and_resolved_without_truncation(
    client: TestClient, head: Api, world: World, owner
) -> None:
    """AC-06: hundreds of historical candidates stay bounded and fail closed if changed."""
    ward = setup_ward(head, world)
    # Synthetic history fixture: 200 active and 200 archived, all sharing one full name.
    owner.execute(
        """INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, archived_at)
           SELECT gen_random_uuid(), %s, %s, 'S' || i::text, 'SYNTHETIC' || i::text,
                  '合成同名甲', CASE WHEN i >= 1200 THEN now() END
           FROM generate_series(1000, 1399) AS i""",
        (world.tenant, world.ward),
    )
    session = start(head, ward)
    sid = dsh_id(owner, session["id"])
    base = f"{ward.base}/ai/sessions/{session['id']}/message-previews"
    preview = head.post(base, {"text": "合成同名甲"})
    assert preview.status_code == 201, preview.text
    marker = preview.json()["model_text"]
    assert marker.startswith("〔待确认人员组：") and len(marker) <= 100
    assert "合成同名甲" not in marker
    assert head.post(base, {"text": "合成同名甲"}).json()["model_text"] == marker
    response = tool(client, sid, "staff_lookup", {"alias": marker})
    candidates = ok(response)
    assert [p["code"] for p in candidates] == [f"S{i}" for i in range(1000, 1400)]
    assert sum(p["active"] for p in candidates) == 200
    assert "合成同名甲" not in response.text and "SYNTHETIC" not in response.text
    owner.execute(
        "UPDATE staff SET name = '不同合成人员乙' WHERE ward_id = %s AND code = 'S1399'",
        (world.ward,),
    )
    changed = tool(client, sid, "staff_lookup", {"alias": marker})
    assert err(changed)["code"] == "STAFF_CANDIDATES_CHANGED"
    assert "重新预览" in err(changed)["message"]


def test_rule_search_matches_public_names_without_indexing_private_names(
    client: TestClient, head: Api, world: World, owner
) -> None:
    """AC-05: model-safe output must not remove the public rule-name search contract."""
    public_label = "新人带教约定"
    private_label = "合成私密病情相关安排"
    ward = small_ward(
        head,
        world,
        rules=[
            entry("public-name", "T02", {"shifts": {"codes": ["A"]}, "min": 1}, label=public_label),
            entry(
                "private-name",
                "T02",
                {"shifts": {"codes": ["A"]}, "min": 2},
                label=private_label,
                meta={"reason_sensitive": True},
            ),
        ],
    )
    sid = dsh_id(owner, start(head, ward)["id"])
    response = tool(client, sid, "rule_search", {"query": public_label})
    assert [item["rule_id"] for item in ok(response)] == ["public-name"]
    assert public_label not in response.text  # filtering is local; output stays structural
    assert ok(tool(client, sid, "rule_search", {"query": private_label})) == []
    assert private_label not in tool(client, sid, "rule_search", {}).text
