"""Service configuration from environment variables."""

from __future__ import annotations

import base64
import binascii
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field


def parse_privacy_keys(raw: str | None) -> dict[str, bytes]:
    """Decode an explicitly supplied keyring without echoing malformed secrets."""
    if not raw:
        return {}
    try:
        encoded = json.loads(raw)
        if not isinstance(encoded, dict):
            raise ValueError
        result: dict[str, bytes] = {}
        for key_id, value in encoded.items():
            if not isinstance(key_id, str) or not key_id or not isinstance(value, str):
                raise ValueError
            key = base64.b64decode(value, validate=True)
            if len(key) != 32:
                raise ValueError
            result[key_id] = key
        return result
    except (ValueError, TypeError, binascii.Error):
        raise RuntimeError(
            "NSCHED_PRIVACY_KEYS_JSON must map key ids to 32-byte Base64 keys"
        ) from None


@dataclass(frozen=True)
class Settings:
    database_dsn: str = field(repr=False)  # application role; never the owner role
    pool_min: int = 1
    pool_max: int = 10
    web_dist: str | None = None  # built web app to serve at / (optional)
    # AI assistant (S05): nsched-bridge control URL, or "fake" for tests and browser
    # checks; the shared service token authenticates both directions.
    bridge_url: str | None = None
    bridge_token: str | None = field(default=None, repr=False)
    privacy_active_key_id: str | None = None
    privacy_keys: Mapping[str, bytes] = field(default_factory=dict, repr=False)

    @classmethod
    def from_env(cls) -> Settings:
        dsn = os.environ.get("NSCHED_DATABASE_DSN")
        if not dsn:
            raise RuntimeError("NSCHED_DATABASE_DSN is not set")
        return cls(
            database_dsn=dsn,
            web_dist=os.environ.get("NSCHED_WEB_DIST") or None,
            bridge_url=os.environ.get("NSCHED_BRIDGE_URL") or None,
            bridge_token=os.environ.get("NSCHED_BRIDGE_TOKEN") or None,
            privacy_active_key_id=os.environ.get("NSCHED_PRIVACY_ACTIVE_KEY_ID") or None,
            privacy_keys=parse_privacy_keys(os.environ.get("NSCHED_PRIVACY_KEYS_JSON")),
        )
