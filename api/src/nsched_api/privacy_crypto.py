"""Explicit authenticated private-field storage (S19 AC-08).

Callers supply both the keyring and the trusted record identity. This module
does not read environment variables, select sensitive fields, or rewrite SQL.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from nsched_api.errors import ApiError

SCHEMA = "nsched-private/v1"
ALGORITHM = "A256GCM"
_ENVELOPE_FIELDS = frozenset({"schema", "alg", "kid", "nonce", "ciphertext"})


def _unavailable() -> ApiError:
    return ApiError(503, "PRIVACY_DATA_UNAVAILABLE", "私密数据无法验证或读取")


def _key_unavailable() -> ApiError:
    return ApiError(503, "PRIVACY_KEY_UNAVAILABLE", "私密数据密钥不可用")


@dataclass(frozen=True)
class PrivacyContext:
    """Trusted storage identity, supplied by business code rather than clients."""

    tenant_id: uuid.UUID | str
    ward_id: uuid.UUID | str
    entity_type: str
    entity_id: uuid.UUID | str
    field: str
    version: int | str

    def aad(self, envelope: Mapping[str, str]) -> bytes:
        values = {
            "tenant_id": str(self.tenant_id),
            "ward_id": str(self.ward_id),
            "entity_type": self.entity_type,
            "entity_id": str(self.entity_id),
            "field": self.field,
            "version": str(self.version),
        }
        if not all(values.values()):
            raise _unavailable()
        return json.dumps(
            {
                "context": values,
                **{key: envelope[key] for key in ("schema", "alg", "kid", "nonce")},
            },
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")


class PrivacyCipher:
    """An instance-scoped AES-256-GCM keyring; no implicit plaintext fallback."""

    def __init__(
        self,
        *,
        active_key_id: str | None = None,
        keys: Mapping[str, bytes] | None = None,
    ) -> None:
        self.active_key_id = active_key_id
        self._keys = dict(keys or {})

    def _key(self, key_id: str | None) -> bytes:
        if key_id is None:
            raise _key_unavailable()
        key = self._keys.get(key_id)
        if not isinstance(key, bytes) or len(key) != 32:
            raise _key_unavailable()
        return key

    def assert_can_seal(self) -> None:
        """Fail before an operation with non-transactional side effects is started."""
        self._key(self.active_key_id)

    def seal_json(self, value: Any, context: PrivacyContext) -> dict[str, str]:
        key = self._key(self.active_key_id)
        assert self.active_key_id is not None
        nonce = os.urandom(12)
        envelope = {
            "schema": SCHEMA,
            "alg": ALGORITHM,
            "kid": self.active_key_id,
            "nonce": base64.b64encode(nonce).decode("ascii"),
        }
        try:
            plaintext = json.dumps(
                value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            ).encode("utf-8")
        except (TypeError, ValueError):
            raise _unavailable() from None
        ciphertext = AESGCM(key).encrypt(nonce, plaintext, context.aad(envelope))
        return envelope | {"ciphertext": base64.b64encode(ciphertext).decode("ascii")}

    def open_json(self, envelope: Any, context: PrivacyContext) -> Any:
        if (
            not isinstance(envelope, dict)
            or set(envelope) != _ENVELOPE_FIELDS
            or not all(isinstance(value, str) for value in envelope.values())
            or envelope["schema"] != SCHEMA
            or envelope["alg"] != ALGORITHM
            or not envelope["kid"]
        ):
            raise _unavailable()
        key = self._key(envelope["kid"])
        try:
            nonce = base64.b64decode(envelope["nonce"], validate=True)
            ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
            if len(nonce) != 12 or len(ciphertext) < 16:
                raise _unavailable()
            plaintext = AESGCM(key).decrypt(nonce, ciphertext, context.aad(envelope))
            return json.loads(plaintext)
        except (InvalidTag, binascii.Error, UnicodeError, ValueError):
            raise _unavailable() from None
