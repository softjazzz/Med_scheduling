"""Private rule version fields, separated from key-independent scheduling data."""

from __future__ import annotations

import uuid
from typing import Any

from nsched_api.db import Conn
from nsched_api.domain.privacy import rule_for_person
from nsched_api.errors import ApiError
from nsched_api.privacy_crypto import PrivacyContext


def _context(tenant_id: Any, ward_id: Any, version: int) -> PrivacyContext:
    return PrivacyContext(
        tenant_id=tenant_id,
        ward_id=ward_id,
        entity_type="rule_set_version",
        entity_id=ward_id,
        field="private_fields",
        version=version,
    )


def requires_private_storage(
    rules: list[dict[str, Any]], note: str | None, *, public_note: bool = False
) -> bool:
    """One classification for version payloads, legacy reads, and request caches."""
    return (note is not None and not public_note) or any(
        (e.get("meta") or {}).get("reason_sensitive")
        or (e.get("meta") or {}).get("quote") is not None
        for e in rules
    )


def pack_version(
    conn: Conn,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    version: int,
    rules: list[dict[str, Any]],
    note: str | None,
    *,
    public_note: bool = False,
) -> tuple[list[dict[str, Any]], str | None, dict[str, str] | None]:
    """Seal original entries/notes; public_note is only for trusted fixed system text."""
    safe_rules = [rule_for_person(e, False) for e in rules]
    safe_note = note if public_note else None
    if not requires_private_storage(rules, note, public_note=public_note):
        return safe_rules, safe_note, None
    envelope = conn.privacy.seal_json(
        {"rules": rules, "note": note}, _context(tenant_id, ward_id, version)
    )
    return safe_rules, safe_note, envelope


def hydrate_version(conn: Conn, row: dict[str, Any], *, private: bool) -> dict[str, Any]:
    """Only authorized callers request original text; safe reads never need keys."""
    if not private:
        return row | {
            "rules": [rule_for_person(e, False) for e in row["rules"]],
            "note": None,
        }
    envelope = row.get("private_fields")
    if envelope is None:
        if requires_private_storage(
            row["rules"], row.get("note"), public_note=row.get("public_note") is True
        ):
            raise ApiError(
                503,
                "PRIVACY_MIGRATION_REQUIRED",
                "旧规则的私密字段需要先完成加密维护",
            )
        return row
    original = conn.privacy.open_json(
        envelope, _context(row["tenant_id"], row["ward_id"], row["version"])
    )
    if (
        not isinstance(original, dict)
        or set(original) != {"rules", "note"}
        or not isinstance(original["rules"], list)
        or (original["note"] is not None and not isinstance(original["note"], str))
    ):
        raise ApiError(503, "PRIVACY_DATA_UNAVAILABLE", "私密数据无法验证或读取")
    return row | original
