"""S19 rule privacy at the HTTP and explicit private-storage contract seams."""

from __future__ import annotations

import json

import pytest
from conftest import Api, World, assert_problem
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from wardkit import BASE_RULES, entry, make_period, small_ward

from nsched_api.app import create_app
from nsched_api.settings import Settings


def private_rule() -> dict:
    return entry(
        "private-rest",
        "T02",
        {"shifts": {"codes": ["A"]}, "min": 1},
        label="合成私密标签甲",
        meta={
            "reason_sensitive": True,
            "reason": "合成私密原因甲",
            "quote": "合成私密原话甲",
        },
    )


def test_private_rule_text_is_encrypted_and_head_nurse_can_read_it(
    head: Api, world: World, owner
) -> None:
    """AC-08: raw persisted fields contain no private plaintext; authorized GET restores it."""
    ward = small_ward(head, world)
    source = private_rule()
    note = "合成私密版本备注甲"
    saved = head.put(
        ward.base + "/rule-set",
        {"expected_version": 1, "rules": [*BASE_RULES, source], "note": note},
    )
    assert saved.status_code == 201, saved.text
    row = owner.execute(
        "SELECT row_to_json(r) FROM rule_set_version r WHERE ward_id = %s AND version = 2",
        (world.ward,),
    ).fetchone()[0]
    persisted = json.dumps(row, ensure_ascii=False)
    assert "合成私密" not in persisted
    assert row["private_fields"]["schema"] == "nsched-private/v1"
    copies = owner.execute(
        "SELECT body FROM idempotency_record WHERE user_id = %s", (world.head_nurse,)
    ).fetchall()
    audits = owner.execute(
        "SELECT row_to_json(a) FROM audit_event a WHERE ward_id = %s", (world.ward,)
    ).fetchall()
    assert "合成私密" not in json.dumps([copies, audits], ensure_ascii=False, default=str)

    fetched = head.get(ward.base + "/rule-set")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["note"] == note
    stored = fetched.json()["rules"][-1]
    assert stored["rule"] == source["rule"]
    for field in ("reason_sensitive", "reason", "quote"):
        assert stored["meta"][field] == source["meta"][field]


def test_private_history_is_restored_only_for_head_nurses(
    head: Api, nurse: Api, world: World
) -> None:
    """AC-05: sensitive quotes without a reason and version notes share the role boundary."""
    ward = small_ward(head, world)
    source = private_rule()
    source["meta"]["reason"] = None
    note = "合成私密版本备注乙"
    saved = head.put(
        ward.base + "/rule-set",
        {"expected_version": 1, "rules": [*BASE_RULES, source], "note": note},
    )
    assert saved.status_code == 201, saved.text

    historical = head.get(ward.base + "/rule-set/versions/2")
    assert historical.status_code == 200, historical.text
    assert historical.json()["note"] == note
    restored = historical.json()["rules"][-1]
    assert restored["rule"] == source["rule"]
    assert restored["meta"]["reason"] is None
    assert restored["meta"]["quote"] == source["meta"]["quote"]
    versions = head.get(ward.base + "/rule-set/versions")
    assert versions.status_code == 200, versions.text
    assert versions.json()[0]["note"] == note

    for suffix in ("", "/versions/2", "/versions"):
        public = nurse.get(ward.base + "/rule-set" + suffix)
        assert public.status_code == 200, public.text
        assert "合成私密" not in public.text
        if suffix != "/versions":
            protected = public.json()["rules"][-1]
            assert protected["meta"]["quote"] is None
            assert protected["meta"]["reason"] == "个人原因"
            assert public.json()["note"] is None


def test_private_rule_with_long_description_still_creates_a_valid_solve_input(
    head: Api, world: World
) -> None:
    """AC-08: a private label's safe substitute must not invalidate a valid rule."""
    ward = small_ward(head, world, n_staff=20, rules=[])
    source = entry(
        "many-persons",
        "T03",
        {
            "staff": {"ids": [person["code"] for person in ward.staff]},
            "shifts": {"codes": ["N"]},
        },
        label="合成私密安排甲",
        meta={"reason_sensitive": True, "reason": "合成私密原因乙"},
    )
    saved = head.put(ward.base + "/rule-set", {"expected_version": 1, "rules": [source]})
    assert saved.status_code == 201, saved.text
    period = make_period(ward)
    job = head.post(ward.base + f"/periods/{period['id']}/solve-jobs", {"time_limit_s": 5})
    assert job.status_code == 202, job.text
    snapshot = head.get(ward.base + f"/solve-jobs/{job.json()['id']}/input")
    assert snapshot.status_code == 200, snapshot.text
    assert "合成私密" not in snapshot.text


def test_private_readback_keeps_confirmation_and_previous_versions(
    head: Api, world: World, owner
) -> None:
    """AC-08: encrypting a new version must not re-confirm unchanged private content."""
    ward = small_ward(head, world)
    source = private_rule()
    saved = head.put(
        ward.base + "/rule-set", {"expected_version": 1, "rules": [*BASE_RULES, source]}
    )
    assert saved.status_code == 201, saved.text
    original = head.get(ward.base + "/rule-set").json()
    before = owner.execute(
        "SELECT rules, private_fields FROM rule_set_version WHERE ward_id = %s AND version = 2",
        (world.ward,),
    ).fetchone()
    saved_again = head.put(
        ward.base + "/rule-set", {"expected_version": 2, "rules": original["rules"]}
    )
    assert saved_again.status_code == 201, saved_again.text
    current = head.get(ward.base + "/rule-set").json()
    assert current["rules"] == original["rules"]
    assert head.get(ward.base + "/rule-set/versions/2").json()["rules"] == original["rules"]
    assert (
        owner.execute(
            "SELECT rules, private_fields FROM rule_set_version WHERE ward_id = %s AND version = 2",
            (world.ward,),
        ).fetchone()
        == before
    )


def test_missing_key_rejects_private_writes_without_losing_rules_or_blocking_scheduling(
    head: Api, world: World, app_dsn: str
) -> None:
    """AC-08: fail closed and rollback; the public engine projection stays key independent."""
    with TestClient(create_app(Settings(database_dsn=app_dsn))) as plain_client:
        plain_head = Api(plain_client, world.head_token)
        plain_nurse = Api(plain_client, world.nurse_token)
        ward = small_ward(plain_head, world)
        body = {"expected_version": 1, "rules": [*BASE_RULES, private_rule()]}
        assert_problem(
            plain_head.put(ward.base + "/rule-set", body, key="retry-with-key"),
            503,
            "PRIVACY_KEY_UNAVAILABLE",
        )
        assert plain_head.get(ward.base + "/rule-set").json()["version"] == 1
        assert len(plain_head.get(ward.base + "/rule-set/versions").json()) == 1

        retried = head.put(ward.base + "/rule-set", body, key="retry-with-key")
        assert retried.status_code == 201, retried.text
        assert_problem(plain_head.get(ward.base + "/rule-set"), 503, "PRIVACY_KEY_UNAVAILABLE")
        for suffix in ("", "/versions/2", "/versions"):
            public = plain_nurse.get(ward.base + "/rule-set" + suffix)
            assert public.status_code == 200, public.text
            assert "合成私密" not in public.text
        period = make_period(ward)
        job = plain_head.post(
            ward.base + f"/periods/{period['id']}/solve-jobs", {"time_limit_s": 5}
        )
        assert job.status_code == 202, job.text
        snapshot = plain_head.get(ward.base + f"/solve-jobs/{job.json()['id']}/input")
        assert snapshot.status_code == 200, snapshot.text
        assert "合成私密" not in snapshot.text


def test_user_notes_require_a_key_but_internal_template_notes_do_not(
    world: World, app_dsn: str
) -> None:
    """AC-08: users cannot opt their free text into the trusted public-note path."""
    with TestClient(create_app(Settings(database_dsn=app_dsn))) as plain_client:
        plain_head = Api(plain_client, world.head_token)
        base = f"/wards/{world.ward}"
        applied = plain_head.post(
            base + "/apply-template", {"template": "apn", "expected_version": 0}
        )
        assert applied.status_code == 201, applied.text
        original = plain_head.get(base + "/rule-set").json()
        assert original["note"] == "套用模板：APN 三班"
        body = {"expected_version": 1, "rules": original["rules"], "note": "合成私密备注丙"}
        assert_problem(plain_head.put(base + "/rule-set", body), 503, "PRIVACY_KEY_UNAVAILABLE")
        assert_problem(
            plain_head.put(base + "/rule-set", body | {"public_note": True}),
            422,
            "VALIDATION_FAILED",
        )
        assert plain_head.get(base + "/rule-set").json() == original


def test_tampered_private_fields_fail_closed_without_exposing_them_to_nurses(
    head: Api, nurse: Api, world: World, owner
) -> None:
    """AC-08: the HTTP boundary must propagate authenticated-storage failures safely."""
    ward = small_ward(head, world)
    saved = head.put(
        ward.base + "/rule-set", {"expected_version": 1, "rules": [*BASE_RULES, private_rule()]}
    )
    assert saved.status_code == 201, saved.text
    envelope = owner.execute(
        "SELECT private_fields FROM rule_set_version WHERE ward_id = %s AND version = 2",
        (world.ward,),
    ).fetchone()[0]
    owner.execute(
        "UPDATE rule_set_version SET private_fields = %s WHERE ward_id = %s AND version = 2",
        (Jsonb(envelope | {"ciphertext": "AAAA"}), world.ward),
    )
    for suffix in ("", "/versions/2", "/versions"):
        assert_problem(head.get(ward.base + "/rule-set" + suffix), 503, "PRIVACY_DATA_UNAVAILABLE")
        public = nurse.get(ward.base + "/rule-set" + suffix)
        assert public.status_code == 200, public.text
        assert "合成私密" not in public.text


def test_original_quote_is_private_even_when_the_rule_reason_is_public(
    head: Api, nurse: Api, world: World, owner
) -> None:
    """AC-08: a quote must not become plaintext merely because its reason is public."""
    ward = small_ward(head, world)
    source = entry(
        "public-rule-private-quote",
        "T02",
        {"shifts": {"codes": ["A"]}, "min": 1},
        label="公开的覆盖安排",
        meta={
            "reason_sensitive": False,
            "reason": "公开的业务需要",
            "quote": "合成私密原话不应降密",
        },
    )
    saved = head.put(
        ward.base + "/rule-set", {"expected_version": 1, "rules": [*BASE_RULES, source]}
    )
    assert saved.status_code == 201, saved.text
    row = owner.execute(
        "SELECT row_to_json(r) FROM rule_set_version r WHERE ward_id = %s AND version = 2",
        (world.ward,),
    ).fetchone()[0]
    assert "合成私密" not in json.dumps(row, ensure_ascii=False)
    assert (
        head.get(ward.base + "/rule-set").json()["rules"][-1]["meta"]["quote"]
        == source["meta"]["quote"]
    )
    for suffix in ("", "/versions/2"):
        public = nurse.get(ward.base + "/rule-set" + suffix)
        assert public.status_code == 200, public.text
        assert "合成私密" not in public.text
        seen = public.json()["rules"][-1]
        assert seen["meta"]["quote"] is None
        assert seen["meta"]["reason"] == "公开的业务需要"
        assert seen["rule"]["business_label"] == "公开的覆盖安排"


@pytest.mark.parametrize("operation", ["current", "history", "versions", "save"])
def test_legacy_note_only_requires_explicit_maintenance_before_private_access(
    head: Api, world: World, owner, app_dsn: str, operation: str
) -> None:
    """AC-08: old user notes must not bypass fail-closed reads or disappear on edit."""
    ward = small_ward(head, world)
    original = head.get(ward.base + "/rule-set").json()
    owner.execute(
        "UPDATE rule_set_version SET note = %s WHERE ward_id = %s AND version = 1",
        ("合成私密旧版本备注", world.ward),
    )
    with TestClient(create_app(Settings(database_dsn=app_dsn))) as plain_client:
        plain_head = Api(plain_client, world.head_token)
        if operation == "save":
            response = plain_head.put(
                ward.base + "/rule-set", {"expected_version": 1, "rules": original["rules"]}
            )
        else:
            suffix = {"current": "", "history": "/versions/1", "versions": "/versions"}[operation]
            response = plain_head.get(ward.base + "/rule-set" + suffix)
        assert_problem(response, 503, "PRIVACY_MIGRATION_REQUIRED")
        plain_nurse = Api(plain_client, world.nurse_token)
        for suffix in ("", "/versions/1", "/versions"):
            public = plain_nurse.get(ward.base + "/rule-set" + suffix)
            assert public.status_code == 200, public.text
            assert "合成私密" not in public.text

    assert owner.execute(
        "SELECT version, note FROM rule_set_version WHERE ward_id = %s ORDER BY version",
        (world.ward,),
    ).fetchall() == [(1, "合成私密旧版本备注")]


@pytest.mark.parametrize("private_field", ["reason", "quote", "note"])
def test_private_rule_write_uses_an_encrypted_idempotency_request_digest(
    head: Api, world: World, owner, private_field: str
) -> None:
    """AC-08: every private-input shape avoids a plaintext payload-hash guessing oracle."""
    ward = small_ward(head, world)
    source = entry(
        "private-cache-input",
        "T02",
        {"shifts": {"codes": ["A"]}, "min": 1},
        label="公开覆盖说明",
    )
    note = None
    if private_field == "reason":
        source["meta"] = {"reason_sensitive": True, "reason": "合成私密理由甲"}
    elif private_field == "quote":
        source["meta"] = {"reason_sensitive": False, "quote": "合成私密原话甲"}
    else:
        note = "合成私密备注甲"
    body = {"expected_version": 1, "rules": [*BASE_RULES, source], "note": note}
    key = f"private-rule-cache-{private_field}"
    written = head.put(ward.base + "/rule-set", body, key=key)
    assert written.status_code == 201, written.text
    digest, cached = owner.execute(
        "SELECT request_hash, body FROM idempotency_record WHERE user_id = %s AND key = %s",
        (world.head_nurse, key),
    ).fetchone()
    assert digest.startswith("v2:")
    assert cached["schema"] == "nsched-private/v1"
    assert "合成私密" not in json.dumps(cached, ensure_ascii=False)
    replayed = head.put(ward.base + "/rule-set", body, key=key)
    assert replayed.status_code == 201, replayed.text
    assert replayed.headers["Idempotent-Replayed"] == "true"
    assert replayed.json() == written.json()
    assert_problem(
        head.put(ward.base + "/rule-set", body | {"note": "合成私密不同备注乙"}, key=key),
        422,
        "IDEMPOTENCY_KEY_REUSED",
    )
    assert len(head.get(ward.base + "/rule-set/versions").json()) == 2
