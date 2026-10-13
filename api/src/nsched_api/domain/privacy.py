"""Audience-specific rule projection, independent of storage encryption (S19)."""

from __future__ import annotations

from typing import Any

from nsched_api.domain.rule_text import describe

SENSITIVE_REASON = "个人原因"


def rule_for_person(entry: dict[str, Any], can_write: bool) -> dict[str, Any]:
    """Quotes are private; the sensitivity flag also protects the reason and label."""
    meta = entry.get("meta") or {}
    if can_write:
        return entry
    if not meta.get("reason_sensitive"):
        return entry | {"meta": meta | {"quote": None}}
    rule = entry["rule"]
    return entry | {
        "rule": rule | {"business_label": describe(rule, {})[:80]},
        "meta": meta | {"reason": SENSITIVE_REASON, "quote": None},
    }


def rule_for_model(entry: dict[str, Any]) -> dict[str, Any]:
    """Models receive structure, never stored free-text explanations or quotations."""
    rule = entry["rule"]
    meta = dict(entry.get("meta") or {})
    meta["reason"] = (
        SENSITIVE_REASON if meta.get("reason") or meta.get("reason_sensitive") else None
    )
    meta["quote"] = None
    meta.pop("confirmed_by", None)
    meta.pop("confirmed_at", None)
    return {"rule": rule | {"business_label": describe(rule, {})[:80]}, "meta": meta}
