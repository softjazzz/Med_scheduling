"""Service configuration from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_dsn: str  # application role; never the owner role
    pool_min: int = 1
    pool_max: int = 10
    web_dist: str | None = None  # built web app to serve at / (optional)
    # AI assistant (S05): nsched-bridge control URL, or "fake" for tests and browser
    # checks; the shared service token authenticates both directions.
    bridge_url: str | None = None
    bridge_token: str | None = None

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
        )
