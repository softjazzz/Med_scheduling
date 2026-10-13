"""Rule-change proposals (S05 AC-05 .. AC-09).

The assistant can only propose. A proposal is validated when created and again,
against the then-current rule set, when a head nurse confirms it (S05-Q7); only
the confirmation writes the rule set, through the same ``save_rule_set`` as the
rules page. Status changes are audited and, when the conversation is recent,
queue a wake-up event for the assistant (S05-Q8).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import Request
from psycopg.types.json import Jsonb

from nsched_api import audit
from nsched_api.auth import WardScope
from nsched_api.db import Conn
from nsched_api.domain.privacy import rule_for_model, rule_for_person
from nsched_api.domain.pseudonym import Pseudonymizer
from nsched_api.domain.rule_text import describe
from nsched_api.domain.rules import RuleEntry, head_entries, validate_entries
from nsched_api.domain.wards import lock_config
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7
from nsched_api.privacy_crypto import PrivacyContext

Kind = Literal["rule.create", "rule.update", "rule.disable"]
Origin = Literal["interview", "history_pattern", "change_followup", "nurse_request"]
EXPIRY = timedelta(days=7)
WAKE_WINDOW = timedelta(hours=2)
STATUS_TEXT = {
    "pending": "待确认",
    "accepted": "已确认",
    "accepted_modified": "修改后确认",
    "rejected": "已拒绝",
    "stale": "已失效",
    "expired": "已过期",
}
KIND_TEXT = {"rule.create": "新增规则", "rule.update": "修改规则", "rule.disable": "停用规则"}
WAKE_STATUSES = frozenset({"accepted", "accepted_modified", "rejected", "stale"})
PRIVATE_FIELDS = frozenset(
    {
        "quote",
        "draft",
        "base_entry",
        "preview",
        "decision_reason",
        "resolved_entry",
        "resolved_preview",
    }
)


class ProposalError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _private_context(row: dict[str, Any]) -> PrivacyContext:
    return PrivacyContext(
        tenant_id=row["tenant_id"],
        ward_id=row["ward_id"],
        entity_type="proposal",
        entity_id=str(row["id"]),
        field="private_fields",
        version=row["private_version"],
    )


def _public_preview(row: dict[str, Any], entry: dict[str, Any] | None) -> dict[str, Any]:
    subject = entry or row["base_entry"]
    description = describe(subject["rule"], {}) if subject else "规则已停用"
    return {
        "readback": f"{KIND_TEXT[row['kind']]}：{description}",
        "description": description,
        "before": describe(row["base_entry"]["rule"], {}) if row["base_entry"] else None,
        "warnings": [],
    }


def pack_private(conn: Conn, row: dict[str, Any]) -> dict[str, Any]:
    """Seal every explanatory field, retaining only key-independent safe structure."""
    envelope = conn.privacy.seal_json(
        {field: row.get(field) for field in PRIVATE_FIELDS}, _private_context(row)
    )
    safe = {
        field: rule_for_model(row[field]) if row.get(field) is not None else None
        for field in ("draft", "base_entry", "resolved_entry")
    }
    return (
        row
        | safe
        | {
            "quote": "",
            "decision_reason": None,
            "preview": _public_preview(row, safe["draft"]),
            "resolved_preview": _public_preview(row, safe["resolved_entry"])
            if row.get("resolved_preview") is not None
            else None,
            "private_fields": envelope,
        }
    )


def hydrate_private(conn: Conn, row: dict[str, Any]) -> dict[str, Any]:
    """Explicitly restore authenticated originals for authorized human operations."""
    if row.get("private_fields") is None:
        raise ApiError(503, "PRIVACY_MIGRATION_REQUIRED", "旧提议的私密字段需要先完成加密维护")
    original = conn.privacy.open_json(row["private_fields"], _private_context(row))
    if (
        not isinstance(original, dict)
        or set(original) != PRIVATE_FIELDS
        or not isinstance(original["quote"], str)
        or not isinstance(original["preview"], dict)
        or any(
            original[field] is not None and not isinstance(original[field], dict)
            for field in ("draft", "base_entry", "resolved_entry", "resolved_preview")
        )
        or (
            original["decision_reason"] is not None
            and not isinstance(original["decision_reason"], str)
        )
    ):
        raise ApiError(503, "PRIVACY_DATA_UNAVAILABLE", "私密数据无法验证或读取")
    return row | original


# -- text in and out ------------------------------------------------------------------------


def restored(pseudo: Pseudonymizer, entry: RuleEntry) -> RuleEntry:
    """Codes in the free text of a model-written entry become names again."""
    rule = entry.rule | {
        "business_label": pseudo.restore(str(entry.rule.get("business_label", "")))
    }
    meta = entry.meta.model_copy(
        update={
            "reason": pseudo.restore(entry.meta.reason) if entry.meta.reason else None,
            "quote": pseudo.restore(entry.meta.quote) if entry.meta.quote else None,
        }
    )
    return entry.model_copy(update={"rule": rule, "meta": meta})


def for_model(pseudo: Pseudonymizer, entry: dict[str, Any] | None) -> dict[str, Any] | None:
    """A stored entry as the model may see it (AC-13)."""
    if entry is None:
        return None
    projected = rule_for_model(entry)
    projected["rule"]["business_label"] = pseudo.outbound(projected["rule"]["business_label"])
    return projected


def _content(entry: dict[str, Any] | None) -> dict[str, Any] | None:
    return None if entry is None else RuleEntry.model_validate(entry).content()


# -- merging onto the current rule set ------------------------------------------------------


def merge(
    entries: list[RuleEntry], kind: str, target: str, entry: RuleEntry | None
) -> tuple[list[RuleEntry], int]:
    """(entries with the change applied, index of the changed entry or -1)."""
    ids = [e.rule.get("id") for e in entries]
    if kind == "rule.create":
        if target in ids:
            raise ProposalError(
                "RULE_ID_EXISTS", f"rule_id {target} 已存在；修改已有规则请用 rule.update"
            )
        assert entry is not None
        return [*entries, entry], len(entries)
    if target not in ids:
        raise ProposalError("RULE_NOT_FOUND", f"没有 rule_id 为 {target} 的规则")
    index = ids.index(target)
    if kind == "rule.disable":
        return [*entries[:index], *entries[index + 1 :]], -1
    assert entry is not None
    if entry.rule.get("id") != target:
        raise ProposalError("RULE_ID_CHANGED", "修改规则时不能改变 rule_id")
    return [*entries[:index], entry, *entries[index + 1 :]], index


def shift_names(conn: Conn, ward_id: uuid.UUID) -> dict[str, str]:
    rows = conn.execute(
        "SELECT code, display_name FROM shift_type WHERE ward_id = %s", (ward_id,)
    ).fetchall()
    return {r["code"]: r["display_name"] for r in rows}


# -- creating -------------------------------------------------------------------------------


def create(
    conn: Conn,
    scope: WardScope,
    *,
    ai_session_id: uuid.UUID,
    call_id: str,
    kind: str,
    target: str | None,
    raw_entry: dict[str, Any] | None,
    quote: str,
    origin: str,
    pseudo: Pseudonymizer,
    trace_id: str,
) -> dict[str, Any]:
    """Validate and record a proposal; returns the stored row. A repeated tool call
    (same session and call id) returns the proposal it created the first time."""
    lock_config(conn, scope.ward_id)
    existing = conn.execute(
        "SELECT * FROM proposal WHERE ai_session_id = %s AND tool_call_id = %s",
        (ai_session_id, call_id),
    ).fetchone()
    if existing is not None:
        return existing
    entry: RuleEntry | None = None
    if kind == "rule.disable":
        if raw_entry is not None:
            raise ProposalError("DRAFT_NOT_ALLOWED", "停用规则不需要 entry")
        if not target:
            raise ProposalError("TARGET_REQUIRED", "停用规则需要 target_rule_id")
    else:
        if raw_entry is None:
            raise ProposalError("DRAFT_REQUIRED", "新增或修改规则需要 entry")
        try:
            parsed = RuleEntry.model_validate(raw_entry)
        except ValueError as err:
            raise ProposalError("DRAFT_INVALID", f"规则草案格式不对：{err}") from err
        meta = parsed.meta.model_copy(
            update={"origin": origin, "confirmed_by": None, "confirmed_at": None}
        )
        entry = restored(pseudo, parsed.model_copy(update={"meta": meta}))
        entry = entry.model_copy(
            update={"meta": entry.meta.model_copy(update={"quote": pseudo.restore(quote)})}
        )
        rule_id = entry.rule.get("id")
        if not isinstance(rule_id, str):
            raise ProposalError("DRAFT_INVALID", "规则草案缺少 rule.id")
        if kind == "rule.update" and target not in (None, rule_id):
            raise ProposalError("RULE_ID_CHANGED", "修改规则时不能改变 rule_id")
        target = rule_id
    assert target is not None
    version, entries = head_entries(conn, scope.ward_id, private=True)
    before = next((e for e in entries if e.rule.get("id") == target), None)
    merged, index = merge(entries, kind, target, entry)
    errors, warnings = validate_entries(conn, scope.ward_id, merged)
    if errors:
        raise ProposalError(
            "DRAFT_REJECTED",
            "规则草案没有通过校验：" + "；".join(e["message"] for e in errors[:5]),
        )
    names = shift_names(conn, scope.ward_id)
    subject = entry if entry is not None else before
    assert subject is not None
    description = describe(subject.rule, names)
    preview = {
        "readback": f"{KIND_TEXT[kind]}：{subject.rule.get('business_label')}",
        "description": description,
        "before": describe(before.rule, names)
        if before is not None and kind != "rule.create"
        else None,
        # only what concerns this rule, not the rest of the rule set
        "warnings": [w for w in warnings if w.get("rule_id") == target],
    }
    prepared = pack_private(
        conn,
        {
            "id": uuid7(),
            "tenant_id": scope.tenant_id,
            "ward_id": scope.ward_id,
            "kind": kind,
            "private_version": 1,
            "quote": pseudo.restore(quote),
            "draft": entry.model_dump(mode="json") if entry is not None else None,
            "base_entry": before.model_dump(mode="json")
            if before is not None and kind != "rule.create"
            else None,
            "preview": preview,
            "decision_reason": None,
            "resolved_entry": None,
            "resolved_preview": None,
        },
    )
    row = conn.execute(
        """
        INSERT INTO proposal (id, tenant_id, ward_id, ai_session_id, kind, target_rule_id, origin,
                              quote, draft, base_entry, base_version, preview, tool_call_id,
                              expires_at, private_fields)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now() + %s, %s)
        RETURNING *
        """,
        (
            prepared["id"],
            scope.tenant_id,
            scope.ward_id,
            ai_session_id,
            kind,
            target,
            origin,
            prepared["quote"],
            Jsonb(prepared["draft"]) if prepared["draft"] is not None else None,
            Jsonb(prepared["base_entry"]) if prepared["base_entry"] is not None else None,
            version,
            Jsonb(prepared["preview"]),
            call_id,
            EXPIRY,
            Jsonb(prepared["private_fields"]),
        ),
    ).fetchone()
    assert row is not None
    conn.execute(
        """
        INSERT INTO audit_event (id, tenant_id, ward_id, actor_user_id, action, target_type,
                                 target_id, detail, trace_id)
        VALUES (%s, %s, %s, %s, 'proposal.create', 'proposal', %s, %s, %s)
        """,
        (
            uuid7(),
            scope.tenant_id,
            scope.ward_id,
            scope.principal.user_id,
            str(row["id"]),
            Jsonb(
                {"via": "ai", "ai_session_id": str(ai_session_id), "kind": kind, "target": target}
            ),
            trace_id,
        ),
    )
    return row


# -- reading --------------------------------------------------------------------------------


def expire_due(conn: Conn, request: Request, scope: WardScope) -> None:
    """Pending proposals past their deadline become expired (S05-Q12)."""
    rows = conn.execute(
        "UPDATE proposal SET status = 'expired', decided_at = now() "
        "WHERE ward_id = %s AND status = 'pending' AND expires_at <= now() RETURNING id",
        (scope.ward_id,),
    ).fetchall()
    for r in rows:
        audit.record(conn, request, scope, "proposal.expire", "proposal", str(r["id"]))


def view(
    row: dict[str, Any], decided_by: str | None = None, *, can_write: bool = False
) -> dict[str, Any]:
    """A proposal for people: names as stored."""
    draft = row["draft"]
    preview = row["preview"]
    resolved_entry = row.get("resolved_entry")
    resolved_preview = row.get("resolved_preview")
    if not can_write:
        if draft is not None:
            draft = rule_for_person(draft, False)
            draft = draft | {"meta": draft["meta"] | {"quote": None}}
        subject = draft or row["base_entry"]
        description = describe(subject["rule"], {}) if subject else "规则已停用"
        preview = {
            "readback": f"{KIND_TEXT[row['kind']]}：{description}",
            "description": description,
            "before": describe(row["base_entry"]["rule"], {}) if row["base_entry"] else None,
            "warnings": [],
        }
        if resolved_entry is not None:
            resolved_entry = rule_for_person(resolved_entry, False)
        if resolved_preview is not None:
            resolved_preview = _public_preview(row, resolved_entry)
    return {
        "id": str(row["id"]),
        "ai_session_id": str(row["ai_session_id"]),
        "kind": row["kind"],
        "kind_text": KIND_TEXT[row["kind"]],
        "target_rule_id": row["target_rule_id"],
        "origin": row["origin"],
        "quote": row["quote"] if can_write else None,
        "draft": draft,
        "preview": preview,
        "resolved_entry": resolved_entry,
        "resolved_preview": resolved_preview,
        "base_version": row["base_version"],
        "status": row["status"],
        "status_text": STATUS_TEXT[row["status"]],
        "decision_reason": row["decision_reason"] if can_write else None,
        "decided_by": decided_by,
        "decided_at": row["decided_at"].isoformat() if row["decided_at"] else None,
        "result_version": row["result_version"],
        "created_at": row["created_at"].isoformat(),
        "expires_at": row["expires_at"].isoformat(),
    }


def model_view(
    row: dict[str, Any], pseudo: Pseudonymizer, names: dict[str, str] | None = None
) -> dict[str, Any]:
    """A proposal as the model may see it (AC-13, AC-16)."""
    adopted = row.get("resolved_entry")
    unknown_adoption = row["status"] == "accepted_modified" and adopted is None
    draft = None if unknown_adoption else adopted or row["draft"]
    subject = draft or row["base_entry"]
    if unknown_adoption:
        description = "历史记录未保存实际采用内容，请查看规则历史"
    else:
        description = (
            pseudo.outbound(describe(subject["rule"], names or {})) if subject else "规则已停用"
        )
    return {
        "proposal_id": str(row["id"]),
        "kind": row["kind"],
        "target_rule_id": row["target_rule_id"],
        "status": row["status"],
        "status_text": STATUS_TEXT[row["status"]],
        "readback": f"{KIND_TEXT[row['kind']]}：{description}",
        "description": description,
        "draft": for_model(pseudo, draft),
        "resolved_entry": for_model(pseudo, adopted),
        "decision_reason": None,
        "result_version": row["result_version"],
        "expires_at": row["expires_at"].isoformat(),
    }


# -- deciding -------------------------------------------------------------------------------


def _locked(conn: Conn, scope: WardScope, proposal_id: uuid.UUID) -> dict[str, Any]:
    lock_config(conn, scope.ward_id)
    row = conn.execute(
        "SELECT * FROM proposal WHERE id = %s AND ward_id = %s FOR UPDATE",
        (proposal_id, scope.ward_id),
    ).fetchone()
    if row is None:
        raise ApiError(404, "PROPOSAL_NOT_FOUND", "没有这个提议")
    if row["status"] == "pending" and row["expires_at"] <= datetime.now(UTC):
        raise ApiError(409, "PROPOSAL_EXPIRED", "提议已过期", "请让 AI 助手重新提议")
    if row["status"] != "pending":
        raise ApiError(
            409,
            "PROPOSAL_NOT_PENDING",
            f"提议{STATUS_TEXT[row['status']]}，不能再处理",
            current_status=row["status"],
        )
    return hydrate_private(conn, row)


def _finish(
    conn: Conn,
    request: Request,
    scope: WardScope,
    row: dict[str, Any],
    status: str,
    reason: str | None = None,
    result_version: int | None = None,
    *,
    resolved_entry: dict[str, Any] | None = None,
    resolved_preview: dict[str, Any] | None = None,
) -> dict[str, Any]:
    original = hydrate_private(conn, row)
    prepared = pack_private(
        conn,
        original
        | {
            "decision_reason": reason,
            "private_version": original["private_version"] + 1,
            "resolved_entry": resolved_entry,
            "resolved_preview": resolved_preview,
        },
    )
    updated = conn.execute(
        """
        UPDATE proposal SET status = %s, decision_reason = %s, decided_by = %s,
               decided_at = now(), result_version = %s, quote = %s, draft = %s,
               base_entry = %s, preview = %s, resolved_entry = %s, resolved_preview = %s,
               private_fields = %s, private_version = %s
        WHERE id = %s RETURNING *
        """,
        (
            status,
            prepared["decision_reason"],
            scope.principal.user_id,
            result_version,
            prepared["quote"],
            Jsonb(prepared["draft"]) if prepared["draft"] is not None else None,
            Jsonb(prepared["base_entry"]) if prepared["base_entry"] is not None else None,
            Jsonb(prepared["preview"]),
            Jsonb(prepared["resolved_entry"]) if prepared["resolved_entry"] is not None else None,
            Jsonb(prepared["resolved_preview"])
            if prepared["resolved_preview"] is not None
            else None,
            Jsonb(prepared["private_fields"]),
            prepared["private_version"],
            row["id"],
        ),
    ).fetchone()
    assert updated is not None
    audit.record(
        conn,
        request,
        scope,
        f"proposal.{status}",
        "proposal",
        str(row["id"]),
        {"result_version": result_version} if result_version else None,
    )
    if status in WAKE_STATUSES:
        conn.execute(
            """
            INSERT INTO ai_event (id, tenant_id, ai_session_id, proposal_id, status, request_id)
            SELECT %s, s.tenant_id, s.id, %s, %s, %s FROM ai_session s
            WHERE s.id = %s AND s.last_user_message_at > now() - %s
            ON CONFLICT (request_id) DO NOTHING
            """,
            (
                uuid7(),
                row["id"],
                status,
                f"proposal_{row['id']}_{status}",
                row["ai_session_id"],
                WAKE_WINDOW,
            ),
        )
    return updated


def accept(
    conn: Conn,
    request: Request,
    scope: WardScope,
    proposal_id: uuid.UUID,
    modified: RuleEntry | None = None,
) -> dict[str, Any]:
    """Confirm, possibly with the head nurse's own version of the rule (S05-Q6, Q7)."""
    from nsched_api.routes.rule_sets import save_rule_set  # noqa: PLC0415 (cycle)

    row = _locked(conn, scope, proposal_id)
    kind, target = row["kind"], row["target_rule_id"]
    if modified is not None:
        if kind == "rule.disable":
            raise ApiError(422, "PROPOSAL_NOT_MODIFIABLE", "停用规则的提议不能修改后确认")
        if modified.rule.get("id") != target:
            raise ApiError(422, "RULE_ID_CHANGED", "修改后确认不能改变规则编号")
        source_sensitive = bool((row["draft"] or {}).get("meta", {}).get("reason_sensitive"))
        meta = modified.meta.model_copy(
            update={
                "origin": row["origin"],
                "quote": row["quote"],
                "reason_sensitive": modified.meta.reason_sensitive or source_sensitive,
            }
        )
        entry: RuleEntry | None = modified.model_copy(update={"meta": meta})
    else:
        entry = RuleEntry.model_validate(row["draft"]) if row["draft"] is not None else None
    version, entries = head_entries(conn, scope.ward_id, private=True)
    current = next((e for e in entries if e.rule.get("id") == target), None)
    stale_reason: str | None = None
    if kind == "rule.create" and current is not None:
        stale_reason = "已经有同编号的规则"
    elif kind != "rule.create":
        if current is None:
            stale_reason = "要修改的规则已被删除"
        elif current.content() != _content(row["base_entry"]):
            stale_reason = "要修改的规则已被他人修改"
    merged: list[RuleEntry] = []
    if stale_reason is None:
        merged, _index = merge(entries, kind, target, entry)
        errors, _warnings = validate_entries(conn, scope.ward_id, merged)
        if errors and modified is not None:
            raise ApiError(
                422, "RULE_INVALID", "规则有错误，未保存", "请按提示修改后再保存", errors
            )
        if errors:
            stale_reason = "在当前规则集上校验未通过：" + "；".join(
                e["message"] for e in errors[:3]
            )
    if stale_reason is not None:
        return _finish(conn, request, scope, row, "stale", stale_reason)
    label = (entry.rule if entry is not None else current.rule if current else {}).get(
        "business_label", target
    )
    new_version, _warnings = save_rule_set(
        conn,
        request,
        scope,
        version,
        merged,
        f"AI 提议{KIND_TEXT[kind]}：{label}"[:200],
    )
    status = "accepted_modified" if modified is not None else "accepted"
    _version, stored = head_entries(conn, scope.ward_id, private=True)
    adopted = next((e for e in stored if e.rule.get("id") == target), None)
    subject = adopted or current
    assert subject is not None
    names = shift_names(conn, scope.ward_id)
    resolved_preview = {
        "readback": f"{KIND_TEXT[kind]}：{subject.rule.get('business_label')}",
        "description": describe(subject.rule, names),
        "before": describe(current.rule, names) if current is not None else None,
        "warnings": [w for w in _warnings if w.get("rule_id") == target],
    }
    return _finish(
        conn,
        request,
        scope,
        row,
        status,
        result_version=new_version,
        resolved_entry=adopted.model_dump(mode="json") if adopted is not None else None,
        resolved_preview=resolved_preview,
    )


def reject(
    conn: Conn, request: Request, scope: WardScope, proposal_id: uuid.UUID, reason: str | None
) -> dict[str, Any]:
    row = _locked(conn, scope, proposal_id)
    return _finish(conn, request, scope, row, "rejected", (reason or "").strip() or None)
