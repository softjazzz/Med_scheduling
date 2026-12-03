"""Rule sets: immutable versions with a head pointer (S03 AC-17 .. AC-20)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import CurrentPrincipal, ReadScope, WardScope, WriteScope, database
from nsched_api.db import Conn, Database
from nsched_api.domain.config import load_shift_types
from nsched_api.domain.privacy import rule_for_person
from nsched_api.domain.rule_catalog import CATALOG
from nsched_api.domain.rule_governance import resolve_effective_governance
from nsched_api.domain.rule_memory import attention, for_period, stamp
from nsched_api.domain.rule_privacy import hydrate_version, pack_version, requires_private_storage
from nsched_api.domain.rule_text import describe
from nsched_api.domain.rules import (
    RuleEntry,
    check_upper_rules_locked,
    head_entries,
    validate_entries,
)
from nsched_api.domain.wards import lock_config
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.routes.periods import load_period

router = APIRouter(tags=["rule-sets"])

MAX_RULES = 500


class RuleSetPut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=0)
    rules: list[RuleEntry] = Field(max_length=MAX_RULES)
    note: str | None = Field(default=None, max_length=200)


class RuleSetCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rules: list[RuleEntry] = Field(max_length=MAX_RULES)


def shift_names(conn: Conn, ward_id: Any) -> dict[str, str]:
    return {r["code"]: r["display_name"] for r in load_shift_types(conn, ward_id, True)}


def user_names(conn: Conn, rules: list[dict[str, Any]]) -> dict[str, str]:
    ids = sorted(
        {str(e["meta"].get("confirmed_by")) for e in rules if e["meta"].get("confirmed_by")}
    )
    if not ids:
        return {}
    rows = conn.execute(
        "SELECT id::text AS id, display_name FROM app_user WHERE id::text = ANY(%s)", (ids,)
    ).fetchall()
    return {r["id"]: r["display_name"] for r in rows}


def masked(entry: dict[str, Any], can_write: bool) -> dict[str, Any]:
    """Sensitive reasons are for head nurses only; others see "个人原因" (PRD F14)."""
    return rule_for_person(entry, can_write)


def with_descriptions(
    rules: list[dict[str, Any]],
    names: dict[str, str],
    users: dict[str, str] | None = None,
    can_write: bool = True,
) -> list[dict]:
    users = users or {}
    return [
        masked(e, can_write)
        | {
            "description": describe(e["rule"], names),
            "confirmed_by_name": users.get(str(e["meta"].get("confirmed_by"))),
        }
        for e in rules
    ]


def version_out(row: dict, with_rules: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {
        "version": row["version"],
        "note": row["note"],
        "created_at": row["created_at"].isoformat(),
        "created_by": row["created_by_name"],
        "rule_count": len(row["rules"]),
    }
    if with_rules:
        out["rules"] = row["rules"]
    return out


_SELECT = """
    SELECT r.tenant_id, r.ward_id, r.version, r.rules, r.note, r.private_fields, r.public_note,
           r.created_at, u.display_name AS created_by_name
    FROM rule_set_version r JOIN app_user u ON u.id = r.created_by
"""


def save_rule_set(
    conn: Conn,
    request: Request,
    scope: WardScope,
    expected_version: int,
    entries: list[RuleEntry],
    note: str | None,
    action: str = "rule_set.save",
    *,
    public_note: bool = False,
) -> tuple[int, list[dict[str, Any]]]:
    """Validate and append a new version; returns (version, warnings)."""
    lock_config(conn, scope.ward_id)
    if scope.principal.role != "nursing_dept":
        gov = resolve_effective_governance(conn, scope.tenant_id, scope.ward_id)
        if gov["strict_monotonic_enforced"]:
            _head_ver, prev_entries = head_entries(conn, scope.ward_id, private=True)
            check_upper_rules_locked(prev_entries, entries)
    errors, warnings = validate_entries(conn, scope.ward_id, entries)
    if errors:
        only_reasons = all(e["code"] == "RULE_REASON_REQUIRED" for e in errors)
        raise ApiError(
            422,
            "RULE_REASON_REQUIRED" if only_reasons else "RULE_INVALID",
            "规则需要补充理由" if only_reasons else "规则有错误，未保存",
            "请按提示修改后再保存",
            errors,
            warnings=warnings,
        )
    row = conn.execute(
        "UPDATE ward SET rule_set_version = rule_set_version + 1 "
        "WHERE id = %s AND rule_set_version = %s RETURNING rule_set_version",
        (scope.ward_id, expected_version),
    ).fetchone()
    if row is None:
        current = conn.execute(
            "SELECT rule_set_version FROM ward WHERE id = %s", (scope.ward_id,)
        ).fetchone()
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "规则集已被他人修改，请刷新后重试",
            current_version=current["rule_set_version"] if current else None,
        )
    version = row["rule_set_version"]
    # The CAS above guarantees expected_version was the head being replaced.
    before = conn.execute(
        "SELECT tenant_id, ward_id, version, rules, note, private_fields, public_note "
        "FROM rule_set_version WHERE ward_id = %s AND version = %s",
        (scope.ward_id, expected_version),
    ).fetchone()
    previous = (
        [RuleEntry.model_validate(e) for e in hydrate_version(conn, before, private=True)["rules"]]
        if before
        else []
    )
    entries = stamp(entries, previous, str(scope.principal.user_id), datetime.now(UTC))
    safe_rules, safe_note, private_fields = pack_version(
        conn,
        scope.tenant_id,
        scope.ward_id,
        version,
        [e.model_dump(mode="json") for e in entries],
        note,
        public_note=public_note,
    )
    conn.execute(
        "INSERT INTO rule_set_version "
        "(tenant_id, ward_id, version, rules, note, created_by, private_fields, public_note) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            scope.tenant_id,
            scope.ward_id,
            version,
            Jsonb(safe_rules),
            safe_note,
            scope.principal.user_id,
            Jsonb(private_fields) if private_fields is not None else None,
            public_note,
        ),
    )
    audit.record(
        conn,
        request,
        scope,
        action,
        "rule_set",
        str(version),
        {"version": version, "rule_count": len(entries)},
    )
    return version, warnings


@router.get("/wards/{ward_id}/rule-set")
def get_head(scope: ReadScope, db: Annotated[Database, Depends(database)]) -> dict[str, Any]:
    can_view_private = scope.principal.can_view_private_rules(scope.ward_id)
    with db.tx_for_scope(scope) as conn:
        row = conn.execute(
            _SELECT + " JOIN ward w ON w.id = r.ward_id AND w.rule_set_version = r.version "
            "WHERE r.ward_id = %s",
            (scope.ward_id,),
        ).fetchone()
        if row is not None:
            row = hydrate_version(conn, row, private=can_view_private)
        names = shift_names(conn, scope.ward_id)
        users = user_names(conn, row["rules"]) if row else {}
    if row is None:
        return {
            "version": 0,
            "rules": [],
            "note": None,
            "created_at": None,
            "created_by": None,
            "rule_count": 0,
        }
    out = version_out(row)
    out["rules"] = with_descriptions(out["rules"], names, users, can_view_private)
    return out


@router.get("/wards/{ward_id}/rule-set/attention")
def get_attention(
    scope: ReadScope, db: Annotated[Database, Depends(database)], on: date | None = None
) -> dict[str, Any]:
    """Rules expired, expiring within 14 days, or due for review (S05 AC-03)."""
    can_view_private = scope.principal.can_view_private_rules(scope.ward_id)
    with db.tx_for_scope(scope) as conn:
        _version, entries = head_entries(conn, scope.ward_id, private=can_view_private)
        names = shift_names(conn, scope.ward_id)
        tz = conn.execute("SELECT timezone FROM ward WHERE id = %s", (scope.ward_id,)).fetchone()
    assert tz is not None
    today = on or datetime.now(ZoneInfo(tz["timezone"])).date()
    by_id = {
        e.rule.get("id"): rule_for_person(e.model_dump(mode="json"), can_view_private)
        for e in entries
    }
    items = [
        a
        | {
            "business_label": by_id[a["rule_id"]]["rule"].get("business_label"),
            "description": describe(by_id[a["rule_id"]]["rule"], names),
        }
        for a in attention(entries, today)
    ]
    return {"on": today.isoformat(), "items": items}


@router.get("/wards/{ward_id}/periods/{period_id}/rule-notes")
def get_rule_notes(
    scope: ReadScope, period_id: uuid.UUID, db: Annotated[Database, Depends(database)]
) -> dict[str, Any]:
    """Rules applied to the whole period although valid for part of it (S05-Q11)."""
    can_view_private = scope.principal.can_view_private_rules(scope.ward_id)
    with db.tx_for_scope(scope) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        _version, entries = head_entries(conn, scope.ward_id, private=can_view_private)
    projected = [
        RuleEntry.model_validate(rule_for_person(e.model_dump(mode="json"), can_view_private))
        for e in entries
    ]
    _rules, notices = for_period(projected, period["start_date"], period["end_date"])
    return {"notices": notices}


@router.get("/wards/{ward_id}/rule-set/versions")
def list_versions(
    scope: ReadScope, db: Annotated[Database, Depends(database)]
) -> list[dict[str, Any]]:
    can_view_private = scope.principal.can_view_private_rules(scope.ward_id)
    with db.tx_for_scope(scope) as conn:
        rows = conn.execute(
            _SELECT + " WHERE r.ward_id = %s ORDER BY r.version DESC", (scope.ward_id,)
        ).fetchall()
        rows = [hydrate_version(conn, r, private=can_view_private) for r in rows]
    return [version_out(r, with_rules=False) for r in rows]


@router.get("/wards/{ward_id}/rule-set/versions/{version}")
def get_version(
    scope: ReadScope, version: int, db: Annotated[Database, Depends(database)]
) -> dict[str, Any]:
    can_view_private = scope.principal.can_view_private_rules(scope.ward_id)
    with db.tx_for_scope(scope) as conn:
        row = conn.execute(
            _SELECT + " WHERE r.ward_id = %s AND r.version = %s", (scope.ward_id, version)
        ).fetchone()
        if row is not None:
            row = hydrate_version(conn, row, private=can_view_private)
        names = shift_names(conn, scope.ward_id)
        users = user_names(conn, row["rules"]) if row else {}
    if row is None:
        raise ApiError(404, "RULE_SET_VERSION_NOT_FOUND", "没有这个规则集版本")
    out = version_out(row)
    out["rules"] = with_descriptions(out["rules"], names, users, can_view_private)
    return out


@router.put("/wards/{ward_id}/rule-set")
def put_rule_set(
    request: Request, scope: WriteScope, key: IdempotencyKey, body: RuleSetPut
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        version, warnings = save_rule_set(
            conn, request, scope, body.expected_version, body.rules, body.note
        )
        return 201, {"version": version, "warnings": warnings}

    payload = body.model_dump(mode="json")
    return run_write(
        request,
        scope,
        key,
        payload,
        operation,
        private_response=requires_private_storage(payload["rules"], body.note),
    )


@router.post("/wards/{ward_id}/rule-set/validate")
def validate_rule_set(
    scope: ReadScope, body: RuleSetCheck, db: Annotated[Database, Depends(database)]
) -> dict[str, Any]:
    """Dry run: same errors and warnings as saving, nothing is written (AC-20)."""
    with db.tx_for_scope(scope) as conn:
        errors, warnings = validate_entries(conn, scope.ward_id, body.rules)
        names = shift_names(conn, scope.ward_id)
    descriptions = [describe(e.rule, names) for e in body.rules]
    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "descriptions": descriptions,
    }


@router.get("/rule-types")
def rule_types(principal: CurrentPrincipal) -> list[dict[str, Any]]:
    """Catalog of rule types for the editor (S13 AC-01)."""
    return [t.as_json() for t in CATALOG.values()]
