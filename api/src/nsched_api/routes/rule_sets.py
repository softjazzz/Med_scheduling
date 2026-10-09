"""Rule sets: immutable versions with a head pointer (S03 AC-17 .. AC-20)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import CurrentPrincipal, ReadScope, WardScope, WriteScope, database
from nsched_api.db import Conn, Database
from nsched_api.domain.config import load_shift_types
from nsched_api.domain.rule_catalog import CATALOG
from nsched_api.domain.rule_text import describe
from nsched_api.domain.rules import RuleEntry, validate_entries
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write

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


def with_descriptions(rules: list[dict[str, Any]], names: dict[str, str]) -> list[dict]:
    return [e | {"description": describe(e["rule"], names)} for e in rules]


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
    SELECT r.version, r.rules, r.note, r.created_at, u.display_name AS created_by_name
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
) -> tuple[int, list[dict[str, Any]]]:
    """Validate and append a new version; returns (version, warnings)."""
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
    conn.execute(
        "INSERT INTO rule_set_version (tenant_id, ward_id, version, rules, note, created_by) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (
            scope.tenant_id,
            scope.ward_id,
            version,
            Jsonb([e.model_dump(mode="json") for e in entries]),
            note,
            scope.principal.user_id,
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
    with db.tx(scope.tenant_id) as conn:
        row = conn.execute(
            _SELECT + " JOIN ward w ON w.id = r.ward_id AND w.rule_set_version = r.version "
            "WHERE r.ward_id = %s",
            (scope.ward_id,),
        ).fetchone()
        names = shift_names(conn, scope.ward_id)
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
    out["rules"] = with_descriptions(out["rules"], names)
    return out


@router.get("/wards/{ward_id}/rule-set/versions")
def list_versions(
    scope: ReadScope, db: Annotated[Database, Depends(database)]
) -> list[dict[str, Any]]:
    with db.tx(scope.tenant_id) as conn:
        rows = conn.execute(
            _SELECT + " WHERE r.ward_id = %s ORDER BY r.version DESC", (scope.ward_id,)
        ).fetchall()
    return [version_out(r, with_rules=False) for r in rows]


@router.get("/wards/{ward_id}/rule-set/versions/{version}")
def get_version(
    scope: ReadScope, version: int, db: Annotated[Database, Depends(database)]
) -> dict[str, Any]:
    with db.tx(scope.tenant_id) as conn:
        row = conn.execute(
            _SELECT + " WHERE r.ward_id = %s AND r.version = %s", (scope.ward_id, version)
        ).fetchone()
        names = shift_names(conn, scope.ward_id)
    if row is None:
        raise ApiError(404, "RULE_SET_VERSION_NOT_FOUND", "没有这个规则集版本")
    out = version_out(row)
    out["rules"] = with_descriptions(out["rules"], names)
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

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.post("/wards/{ward_id}/rule-set/validate")
def validate_rule_set(
    scope: ReadScope, body: RuleSetCheck, db: Annotated[Database, Depends(database)]
) -> dict[str, Any]:
    """Dry run: same errors and warnings as saving, nothing is written (AC-20)."""
    with db.tx(scope.tenant_id) as conn:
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
