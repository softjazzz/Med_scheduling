"""S19: proposal privacy through HTTP and the approved sealed-storage boundary."""

from __future__ import annotations

import json

import pytest
from conftest import Api, World, assert_problem
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_ai import app as app
from test_ai import draft, dsh_id, fake, ok, propose, setup_ward, start, tool

from nsched_api.app import create_app
from nsched_api.settings import Settings


def test_proposal_storage_seals_original_text_but_head_can_read_it(
    client: TestClient, head: Api, world: World, owner
) -> None:
    ward = setup_ward(head, world)
    session = start(head, ward)
    entry = draft(ward.code_of(2))
    entry["rule"]["business_label"] = "合成私密标签甲"
    entry["meta"] |= {"reason": "合成私密理由甲", "reason_sensitive": True}
    created = ok(
        tool(
            client,
            dsh_id(owner, session["id"]),
            "propose_rule_change",
            {"kind": "rule.create", "entry": entry, "quote": "合成私密原话甲"},
        )
    )[0]
    stored = owner.execute(
        "SELECT to_jsonb(p) FROM proposal p WHERE id = %s", (created["proposal_id"],)
    ).fetchone()[0]
    serialized = json.dumps(stored, ensure_ascii=False)
    for private in ("合成私密标签甲", "合成私密理由甲", "合成私密原话甲"):
        assert private not in serialized
    assert stored["private_fields"]["schema"] == "nsched-private/v1"
    viewed = head.get(f"{ward.base}/ai/proposals").json()[0]
    assert viewed["quote"] == "合成私密原话甲"
    assert viewed["draft"]["rule"]["business_label"] == "合成私密标签甲"
    assert viewed["draft"]["meta"]["reason"] == "合成私密理由甲"


def test_rejection_keeps_private_reason_out_of_storage_and_idempotent_copy(
    client: TestClient, head: Api, nurse: Api, world: World, owner
) -> None:
    ward = setup_ward(head, world)
    sid = dsh_id(owner, start(head, ward)["id"])
    proposal = propose(client, sid, ward.code_of(2), quote="合成私密原话乙")
    path = f"{ward.base}/ai/proposals/{proposal['proposal_id']}/reject"
    body = {"reason": "合成私密拒绝理由乙"}
    response = head.post(path, body, key="sealed-rejection")
    assert response.status_code == 200, response.text
    assert response.json()["decision_reason"] == body["reason"]
    assert response.json()["quote"] == "合成私密原话乙"
    assert head.post(path, body, key="sealed-rejection").json() == response.json()
    raw = owner.execute(
        "SELECT to_jsonb(p) FROM proposal p WHERE id = %s", (proposal["proposal_id"],)
    ).fetchone()[0]
    cached = owner.execute(
        "SELECT body FROM idempotency_record WHERE key = 'sealed-rejection'"
    ).fetchone()[0]
    assert raw["private_version"] == 2
    for private in ("合成私密原话乙", "合成私密拒绝理由乙"):
        assert private not in json.dumps([raw, cached], ensure_ascii=False)
        assert private not in nurse.get(f"{ward.base}/ai/proposals").text
    assert cached["schema"] == "nsched-private/v1"


def test_modified_confirmation_preserves_private_history_and_reports_actual_rule(
    app: FastAPI, client: TestClient, head: Api, nurse: Api, world: World, owner
) -> None:
    ward = setup_ward(head, world)
    before = head.get(f"{ward.base}/rule-set").json()["rules"]
    unchanged = next(e for e in before if e["rule"]["id"] == "no-nights")
    session = start(head, ward)
    sid = dsh_id(owner, session["id"])
    session_path = f"{ward.base}/ai/sessions/{session['id']}"
    preview = head.post(session_path + "/message-previews", {"text": "请查看排班规则"})
    assert preview.status_code == 201, preview.text
    sent = head.post(session_path + "/messages", {"preview_id": preview.json()["id"]})
    assert sent.status_code == 202, sent.text
    code = ward.code_of(2)
    original = draft(code)
    original["rule"]["business_label"] = "合成私密初稿"
    original["meta"] |= {"reason": "合成私密初稿理由", "reason_sensitive": True}
    proposal = propose(client, sid, code, entry=original, quote="合成私密原话丙")
    modified = draft(code)  # the editor omits the source sensitivity flag
    modified["rule"]["params"]["shifts"] = {"codes": ["A"]}
    modified["rule"]["business_label"] = "合成私密采用稿"
    modified["meta"] |= {"reason": "合成私密采用理由", "valid_until": "2027-02-28"}
    accepted = head.post(
        f"{ward.base}/ai/proposals/{proposal['proposal_id']}/accept",
        {"entry": modified},
        key="sealed-accept",
    )
    assert accepted.status_code == 200, accepted.text
    current = head.get(f"{ward.base}/rule-set").json()["rules"]
    assert next(e for e in current if e["rule"]["id"] == "no-nights") == unchanged
    actual = next(e for e in current if e["rule"]["id"] == "ai-no-nights")
    assert actual["meta"]["reason_sensitive"] is True
    assert actual["meta"]["quote"] == "合成私密原话丙"
    card = accepted.json()
    assert card["draft"]["rule"]["business_label"] == "合成私密初稿"
    assert card["draft"]["rule"]["params"]["shifts"] == {"codes": ["N"]}
    assert card["resolved_entry"]["rule"] == actual["rule"]
    assert card["resolved_entry"]["meta"] == actual["meta"]
    assert "合成私密采用稿" in card["resolved_preview"]["readback"]
    public = nurse.get(f"{ward.base}/ai/proposals")
    assert public.status_code == 200 and "合成私密" not in public.text
    public_card = next(p for p in public.json() if p["id"] == proposal["proposal_id"])
    assert public_card["resolved_entry"]["rule"]["params"]["shifts"] == {"codes": ["A"]}
    model = ok(tool(client, sid, "proposal_status", {"proposal_id": proposal["proposal_id"]}))[0]
    assert model["draft"]["rule"]["params"]["shifts"] == {"codes": ["A"]}
    assert model["draft"]["meta"]["valid_until"] == "2027-02-28"
    bridge = fake(app)
    event = next(m.text for m in bridge.sessions[sid].messages if "<nsched-event/v1" in m.text)
    assert f"{code} 不能上A" in event and f"{code} 不能上N" not in event
    latest_context = bridge.contexts[sid][-1]
    assert f"{code} 不能上A" in latest_context
    assert "合成私密" not in json.dumps([model, event, latest_context], ensure_ascii=False)
    rows = owner.execute("SELECT to_jsonb(p) FROM proposal p").fetchall()
    versions = owner.execute("SELECT to_jsonb(r) FROM rule_set_version r").fetchall()
    cached = owner.execute(
        "SELECT body FROM idempotency_record WHERE key='sealed-accept'"
    ).fetchone()[0]
    assert "合成私密" not in json.dumps([rows, versions, cached], ensure_ascii=False)


def test_legacy_modified_proposal_does_not_claim_its_draft_was_adopted(
    client: TestClient, head: Api, world: World, owner
) -> None:
    ward = setup_ward(head, world)
    sid = dsh_id(owner, start(head, ward)["id"])
    proposal = propose(client, sid, ward.code_of(2))
    # A converted legacy record has its original draft but no adopted snapshot.
    owner.execute(
        "UPDATE proposal SET status='accepted_modified', decided_at=now(), result_version=3 "
        "WHERE id=%s",
        (proposal["proposal_id"],),
    )
    status = ok(tool(client, sid, "proposal_status", {"proposal_id": proposal["proposal_id"]}))[0]
    assert status["status"] == "accepted_modified"
    assert status["draft"] is None and status["resolved_entry"] is None
    assert "历史记录未保存实际采用内容" in status["description"]
    card = head.get(f"{ward.base}/ai/proposals").json()[0]
    assert card["draft"]["rule"]["params"]["shifts"] == {"codes": ["N"]}
    assert card["resolved_entry"] is None


@pytest.mark.parametrize("kind", ["rule.update", "rule.disable"])
def test_private_base_survives_update_and_disable_proposal(
    client: TestClient, head: Api, nurse: Api, world: World, owner, kind: str
) -> None:
    ward = setup_ward(head, world)
    sid = dsh_id(owner, start(head, ward)["id"])
    target = next(
        e
        for e in head.get(f"{ward.base}/rule-set").json()["rules"]
        if e["rule"]["id"] == "no-nights"
    )
    body = {"kind": kind, "target_rule_id": "no-nights", "quote": "合成私密变更原话"}
    if kind == "rule.update":
        body["entry"] = target | {"meta": target["meta"] | {"valid_until": "2027-02-28"}}
    proposal = ok(tool(client, sid, "propose_rule_change", body))[0]
    raw = owner.execute(
        "SELECT to_jsonb(p) FROM proposal p WHERE id=%s", (proposal["proposal_id"],)
    ).fetchone()[0]
    for private in ("家属住院需陪护", "合成护士1说的", "合成私密变更原话"):
        assert private not in json.dumps(raw, ensure_ascii=False)
        assert private not in nurse.get(f"{ward.base}/ai/proposals").text
    accepted = head.post(f"{ward.base}/ai/proposals/{proposal['proposal_id']}/accept", {})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "accepted"
    rules = head.get(f"{ward.base}/rule-set").json()["rules"]
    adopted = next((e for e in rules if e["rule"]["id"] == "no-nights"), None)
    if kind == "rule.update":
        assert adopted is not None
        assert adopted["meta"]["reason"] == "家属住院需陪护"
        assert adopted["meta"]["valid_until"] == "2027-02-28"
        assert accepted.json()["resolved_entry"]["meta"] == adopted["meta"]
    else:
        assert adopted is None
        assert accepted.json()["resolved_entry"] is None
    assert accepted.json()["resolved_preview"] is not None


def test_plain_proposal_acceptance_seals_quote_in_formal_rule(
    client: TestClient, head: Api, world: World, owner
) -> None:
    ward = setup_ward(head, world)
    sid = dsh_id(owner, start(head, ward)["id"])
    proposal = propose(client, sid, ward.code_of(2), quote="合成未标敏感原话")
    response = head.post(f"{ward.base}/ai/proposals/{proposal['proposal_id']}/accept", {})
    assert response.status_code == 200, response.text
    adopted = response.json()["resolved_entry"]
    assert adopted["meta"]["reason_sensitive"] is False
    assert adopted["meta"]["quote"] == "合成未标敏感原话"
    raw = owner.execute("SELECT to_jsonb(r) FROM rule_set_version r").fetchall()
    assert "合成未标敏感原话" not in json.dumps(raw, ensure_ascii=False)


def test_missing_key_blocks_head_but_keeps_nurse_proposal_projection_available(
    app_dsn: str, client: TestClient, head: Api, world: World, owner
) -> None:
    ward = setup_ward(head, world)
    sid = dsh_id(owner, start(head, ward)["id"])
    propose(client, sid, ward.code_of(2), quote="合成私密缺钥原话")
    unavailable = create_app(Settings(database_dsn=app_dsn))
    with TestClient(unavailable, raise_server_exceptions=False) as browser:
        path = f"{ward.base}/ai/proposals"
        public = Api(browser, world.nurse_token).get(path)
        assert public.status_code == 200 and "合成私密缺钥原话" not in public.text
        assert_problem(Api(browser, world.head_token).get(path), 503, "PRIVACY_KEY_UNAVAILABLE")


@pytest.mark.parametrize("damage", ["other_record", "version", "missing"])
def test_proposal_private_reads_fail_closed_on_untrusted_storage(
    client: TestClient, head: Api, nurse: Api, world: World, owner, damage: str
) -> None:
    ward = setup_ward(head, world)
    sid = dsh_id(owner, start(head, ward)["id"])
    first = propose(client, sid, ward.code_of(2), quote="合成私密第一封套")
    second = propose(
        client,
        sid,
        ward.code_of(3),
        entry=draft(ward.code_of(3), "second"),
        quote="合成私密第二封套",
    )
    pid = first["proposal_id"]
    if damage == "other_record":
        owner.execute(
            "UPDATE proposal SET private_fields=(SELECT private_fields FROM proposal WHERE id=%s) "
            "WHERE id=%s",
            (second["proposal_id"], pid),
        )
    elif damage == "version":
        owner.execute("UPDATE proposal SET private_version=private_version+1 WHERE id=%s", (pid,))
    else:
        owner.execute("UPDATE proposal SET private_fields=NULL WHERE id=%s", (pid,))
    assert_problem(
        head.get(f"{ward.base}/ai/proposals"),
        503,
        "PRIVACY_MIGRATION_REQUIRED" if damage == "missing" else "PRIVACY_DATA_UNAVAILABLE",
    )
    public = nurse.get(f"{ward.base}/ai/proposals")
    assert public.status_code == 200 and "合成私密" not in public.text


def test_repeated_tool_call_keeps_one_private_proposal(
    client: TestClient, head: Api, world: World, owner
) -> None:
    ward = setup_ward(head, world)
    sid = dsh_id(owner, start(head, ward)["id"])
    body = {"kind": "rule.create", "entry": draft(ward.code_of(2)), "quote": "合成私密重复原话"}
    first = ok(tool(client, sid, "propose_rule_change", body, call_id="repeat-private"))[0]
    again = ok(tool(client, sid, "propose_rule_change", body, call_id="repeat-private"))[0]
    assert first == again
    cards = head.get(f"{ward.base}/ai/proposals").json()
    assert len(cards) == 1 and cards[0]["quote"] == "合成私密重复原话"
