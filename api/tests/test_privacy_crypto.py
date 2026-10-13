"""S19 AC-08: the explicit private-field storage boundary authenticates context."""

from __future__ import annotations

import base64
import json
import os
from dataclasses import replace

import pytest

from nsched_api.errors import ApiError
from nsched_api.privacy_crypto import PrivacyCipher, PrivacyContext
from nsched_api.settings import Settings


@pytest.fixture
def context() -> PrivacyContext:
    return PrivacyContext("tenant-a", "ward-a", "proposal", "proposal-a", "private_fields", 1)


def test_private_payload_rejects_cross_ward_copy_and_ciphertext_tampering() -> None:
    cipher = PrivacyCipher(active_key_id="test-v1", keys={"test-v1": os.urandom(32)})
    context = PrivacyContext(
        tenant_id="synthetic-tenant",
        ward_id="synthetic-ward",
        entity_type="proposal",
        entity_id="synthetic-proposal",
        field="private_fields",
        version=1,
    )
    private = {"reason": "合成敏感原因", "quote": "合成私密原话"}
    envelope = cipher.seal_json(private, context)
    assert cipher.open_json(envelope, context) == private

    with pytest.raises(ApiError, match="PRIVACY_DATA_UNAVAILABLE"):
        cipher.open_json(envelope, replace(context, ward_id="other-ward"))

    changed = dict(envelope)
    ciphertext = bytearray(base64.b64decode(envelope["ciphertext"]))
    ciphertext[0] ^= 1
    changed["ciphertext"] = base64.b64encode(ciphertext).decode("ascii")
    with pytest.raises(ApiError, match="PRIVACY_DATA_UNAVAILABLE"):
        cipher.open_json(changed, context)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("tenant_id", "tenant-b"),
        ("ward_id", "ward-b"),
        ("entity_type", "rule_set_version"),
        ("entity_id", "proposal-b"),
        ("field", "other_field"),
        ("version", 2),
    ],
)
def test_every_storage_identity_component_is_authenticated(
    context: PrivacyContext, field: str, value: str | int
) -> None:
    cipher = PrivacyCipher(active_key_id="test", keys={"test": os.urandom(32)})
    envelope = cipher.seal_json({"text": "合成私密"}, context)
    with pytest.raises(ApiError, match="PRIVACY_DATA_UNAVAILABLE"):
        cipher.open_json(envelope, replace(context, **{field: value}))


def test_private_envelopes_use_fresh_nonces_and_rotation_keeps_old_keys_readable(
    context: PrivacyContext,
) -> None:
    old_key = os.urandom(32)
    before = PrivacyCipher(active_key_id="v1", keys={"v1": old_key})
    first = before.seal_json({"text": "合成私密"}, context)
    second = before.seal_json({"text": "合成私密"}, context)
    assert len(base64.b64decode(first["nonce"])) == 12
    assert first["nonce"] != second["nonce"]
    assert first["ciphertext"] != second["ciphertext"]
    assert "合成私密" not in json.dumps(first, ensure_ascii=False)

    after = PrivacyCipher(active_key_id="v2", keys={"v1": old_key, "v2": os.urandom(32)})
    assert after.open_json(first, context) == {"text": "合成私密"}
    assert after.seal_json({"text": "合成私密"}, context)["kid"] == "v2"
    with pytest.raises(ApiError, match="PRIVACY_DATA_UNAVAILABLE"):
        after.open_json(first | {"kid": "v2"}, context)


def test_unavailable_or_wrong_keys_never_fall_back_to_plaintext(context: PrivacyContext) -> None:
    cipher = PrivacyCipher(active_key_id="test", keys={"test": os.urandom(32)})
    envelope = cipher.seal_json({"text": "合成私密"}, context)
    with pytest.raises(ApiError, match="PRIVACY_KEY_UNAVAILABLE"):
        PrivacyCipher().seal_json({"text": "合成私密"}, context)
    with pytest.raises(ApiError, match="PRIVACY_KEY_UNAVAILABLE"):
        PrivacyCipher().open_json(envelope, context)
    with pytest.raises(ApiError, match="PRIVACY_DATA_UNAVAILABLE"):
        PrivacyCipher(keys={"test": os.urandom(32)}).open_json(envelope, context)


@pytest.mark.parametrize(
    "mutation",
    [
        {"schema": "nsched-private/v2"},
        {"alg": "plaintext"},
        {"nonce": "not-base64"},
        {"nonce": "AA=="},
        {"ciphertext": "AA=="},
        {"ciphertext": "not-base64"},
        {"extra": "ignored?"},
    ],
)
def test_malformed_envelopes_are_not_returned_as_plaintext(
    context: PrivacyContext, mutation: dict[str, str]
) -> None:
    cipher = PrivacyCipher(active_key_id="test", keys={"test": os.urandom(32)})
    envelope = cipher.seal_json({"text": "合成私密"}, context)
    with pytest.raises(ApiError, match="PRIVACY_DATA_UNAVAILABLE"):
        cipher.open_json(envelope | mutation, context)


def test_settings_read_an_explicit_keyring_without_printing_it(monkeypatch: pytest.MonkeyPatch):
    secret = os.urandom(32)
    encoded = base64.b64encode(secret).decode("ascii")
    monkeypatch.setenv("NSCHED_DATABASE_DSN", "synthetic-dsn-never-connected")
    monkeypatch.setenv("NSCHED_PRIVACY_ACTIVE_KEY_ID", "test")
    monkeypatch.setenv("NSCHED_PRIVACY_KEYS_JSON", json.dumps({"test": encoded}))
    settings = Settings.from_env()
    assert settings.privacy_active_key_id == "test"
    assert settings.privacy_keys == {"test": secret}
    assert encoded not in repr(settings)
    assert repr(secret) not in repr(settings)

    monkeypatch.delenv("NSCHED_PRIVACY_ACTIVE_KEY_ID")
    monkeypatch.delenv("NSCHED_PRIVACY_KEYS_JSON")
    disabled = Settings.from_env()
    assert disabled.privacy_active_key_id is None
    assert not disabled.privacy_keys


def test_bad_key_configuration_does_not_echo_secret_values(monkeypatch: pytest.MonkeyPatch):
    marker = "synthetic-invalid-private-key"
    monkeypatch.setenv("NSCHED_DATABASE_DSN", "synthetic-dsn-never-connected")
    monkeypatch.setenv("NSCHED_PRIVACY_KEYS_JSON", json.dumps({"test": marker}))
    with pytest.raises(RuntimeError) as caught:
        Settings.from_env()
    assert marker not in str(caught.value)
