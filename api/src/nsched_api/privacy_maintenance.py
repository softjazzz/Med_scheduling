"""Explicit, owner-only legacy privacy maintenance. Never run on service startup."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Any, NoReturn

import psycopg
from nsched_engine.problem.models import RuleInstance
from nsched_engine.templates.params import PARAM_ADAPTERS
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb

from nsched_api.db import Conn, connect_dicts, trusted
from nsched_api.domain import proposals
from nsched_api.domain.rule_privacy import hydrate_version, pack_version
from nsched_api.domain.rule_text import describe
from nsched_api.domain.rules import RuleEntry
from nsched_api.errors import ApiError
from nsched_api.pgcluster import APP_ROLE
from nsched_api.privacy_crypto import PrivacyCipher
from nsched_api.settings import parse_privacy_keys

SCHEMA = "nsched-privacy-maintenance/v1"
TABLES = (
    "rule_set_version",
    "proposal",
    "solve_input",
    "solve_result",
    "ai_session",
    "ai_event",
    "roster_version",
    "roster_publication",
    "audit_event",
    "idempotency_record",
)


class MaintenanceError(Exception):
    """Only fixed, non-sensitive codes leave the maintenance boundary."""


class SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise MaintenanceError("MAINTENANCE_ARGUMENTS_REQUIRED") from None


def target_dsn() -> str:
    """Validate one explicitly configured maintenance target before connecting."""
    dsn = os.environ.get("NSCHED_OWNER_DSN", "")
    try:
        parts = conninfo_to_dict(dsn)
        port = int(str(parts.get("port") or ""))
    except (ValueError, psycopg.Error):
        raise MaintenanceError("MAINTENANCE_TARGET_REJECTED") from None
    if (
        not 1 <= port <= 65535
        or port == 5432
        or not all(parts.get(key) for key in ("host", "dbname", "user"))
        or parts["user"] == APP_ROLE
        or "service" in parts
        or "," in str(parts["host"])
    ):
        raise MaintenanceError("MAINTENANCE_TARGET_REJECTED")
    return dsn


def check_target(conn: Conn, tenant: uuid.UUID, ward: uuid.UUID) -> None:
    """Require the table owner and a concrete authorized maintenance scope."""
    role = conn.execute(
        "SELECT current_user AS actor, pg_get_userbyid(relowner) AS owner "
        "FROM pg_class WHERE oid = 'rule_set_version'::regclass"
    ).fetchone()
    if role is None or role["actor"] != role["owner"] or role["actor"] == APP_ROLE:
        raise MaintenanceError("MAINTENANCE_OWNER_REQUIRED")
    if (
        conn.execute(
            "SELECT 1 FROM ward WHERE tenant_id = %s AND id = %s", (tenant, ward)
        ).fetchone()
        is None
    ):
        raise MaintenanceError("MAINTENANCE_TARGET_NOT_FOUND")


def _digest(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _legacy_rule_status(row: dict[str, Any]) -> tuple[str, str]:
    private = row["note"] is not None and not row.get("public_note", False)
    try:
        if not isinstance(row["rules"], list):
            raise ValueError
        for entry in row["rules"]:
            parsed = RuleEntry.model_validate(entry)
            if any(entry.get(field) is not None for field in ("description", "confirmed_by_name")):
                return "review_required", "UNCLASSIFIED_RULE_TEXT"
            rule = RuleInstance.model_validate(parsed.rule)
            PARAM_ADAPTERS[rule.template].validate_python(rule.params)
            private = private or parsed.meta.reason_sensitive or parsed.meta.quote is not None
            if not parsed.meta.reason_sensitive and (
                parsed.meta.reason is not None or rule.business_label != describe(parsed.rule, {})
            ):
                return "review_required", "UNCLASSIFIED_RULE_TEXT"
    except (ValueError, KeyError, TypeError):
        return "review_required", "UNKNOWN_RULE_STRUCTURE"
    return (
        ("convertible", "SUPPORTED_RULE_FIELDS") if private else ("unchanged", "NO_PRIVATE_FIELDS")
    )


def _rule_status(conn: Conn, row: dict[str, Any]) -> tuple[str, str]:
    if row.get("private_fields") is None:
        return _legacy_rule_status(row)
    try:
        original = hydrate_version(conn, row, private=True)
        status, reason = _legacy_rule_status(original)
        if status == "review_required":
            return status, reason
        rules, note, _ = pack_version(
            conn,
            row["tenant_id"],
            row["ward_id"],
            row["version"],
            original["rules"],
            original["note"],
            public_note=bool(row.get("public_note")),
        )
        if row["rules"] != rules or row["note"] != note:
            return "review_required", "PUBLIC_PRIVATE_MISMATCH"
    except ApiError as err:
        return "review_required", err.code
    return "verified", "AUTHENTICATED_RULE_FIELDS"


def _proposal_status(conn: Conn, row: dict[str, Any]) -> tuple[str, str]:
    try:
        sealed = row.get("private_fields") is not None
        original = proposals.hydrate_private(conn, row) if sealed else row
        if not isinstance(original["quote"], str) or not isinstance(original["preview"], dict):
            raise ValueError
        for field in ("draft", "base_entry", "resolved_entry"):
            if original[field] is not None:
                entry = RuleEntry.model_validate(original[field])
                rule = RuleInstance.model_validate(entry.rule)
                PARAM_ADAPTERS[rule.template].validate_python(rule.params)
        if sealed:
            packed = proposals.pack_private(conn, original)
            if any(row[field] != packed[field] for field in proposals.PRIVATE_FIELDS):
                return "review_required", "PUBLIC_PRIVATE_MISMATCH"
            return "verified", "AUTHENTICATED_PROPOSAL_FIELDS"
    except ApiError as err:
        return "review_required", err.code
    except (ValueError, KeyError, TypeError):
        return "review_required", "UNKNOWN_PROPOSAL_STRUCTURE"
    return "convertible", "SUPPORTED_PROPOSAL_FIELDS"


def _implementation_digest() -> str:
    root = Path(__file__).parent
    paths = (
        Path(__file__),
        root / "domain" / "rule_privacy.py",
        root / "domain" / "privacy.py",
        root / "domain" / "rule_text.py",
        root / "domain" / "proposals.py",
        root / "privacy_crypto.py",
    )
    return _digest([hashlib.sha256(path.read_bytes()).hexdigest() for path in paths])


def _scan(conn: Conn, tenant: uuid.UUID, ward: uuid.UUID) -> dict[str, Any]:
    collections: dict[str, list[dict[str, Any]]] = {}
    for table in TABLES:
        if table == "ai_event":
            collections[table] = conn.execute(
                "SELECT e.* FROM ai_event e JOIN ai_session s "
                "ON s.id = e.ai_session_id AND s.tenant_id = e.tenant_id "
                "WHERE e.tenant_id = %s AND s.ward_id = %s ORDER BY e.id",
                (tenant, ward),
            ).fetchall()
            continue
        scoped = table != "idempotency_record"
        query = f"SELECT * FROM {table} WHERE tenant_id = %s"
        if scoped:
            query += " AND ward_id = %s"
        ordering = "version" if table == "rule_set_version" else "user_id, key"
        if table not in {"rule_set_version", "idempotency_record"}:
            ordering = "id"
        collections[table] = conn.execute(
            trusted(query + f" ORDER BY {ordering}"), (tenant, ward) if scoped else (tenant,)
        ).fetchall()
    records = []
    for table, rows in collections.items():
        for row in rows:
            identity = str(row.get("id") or f"{ward}:{row.get('version')}")
            status, reason = "review_required", "UNSUPPORTED_HISTORY_COPY"
            if table == "rule_set_version":
                status, reason = _rule_status(conn, row)
            elif table == "proposal":
                status, reason = _proposal_status(conn, row)
            elif table == "solve_result" and row["diagnosis"] is None:
                continue
            elif table == "ai_session":
                if row["title"] is None or (
                    row.get("privacy_version") == 1 and row["title"] == "排班对话"
                ):
                    continue
            elif table == "ai_event":
                if row["last_error"] in (
                    None,
                    "",
                    "AI_UNAVAILABLE",
                    "AI_SESSION_PRIVACY_UPGRADE_REQUIRED",
                ):
                    continue
                reason = "UNCLASSIFIED_AI_EVENT_ERROR"
            elif (table in {"roster_version", "roster_publication"} and row["note"] is None) or (
                table == "audit_event" and not row["detail"]
            ):
                continue
            elif table == "idempotency_record":
                # A client-supplied key can itself contain private text. Never display it.
                identity = _digest([str(row["user_id"]), row["key"]])
                reason = "UNATTRIBUTED_IDEMPOTENCY_RESPONSE"
            records.append(
                {"table": table, "record_id": identity, "status": status, "reason": reason}
            )
    counts = {
        status: sum(row["status"] == status for row in records)
        for status in ("convertible", "verified", "unchanged")
    }
    counts["blocked"] = sum(row["status"] == "review_required" for row in records)
    return {
        "schema": SCHEMA,
        "tenant": str(tenant),
        "ward": str(ward),
        "database_binding": _digest([conn.info.host, conn.info.port, conn.info.dbname]),
        "database_revision": [
            row["version_num"]
            for row in conn.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
        ],
        "implementation_digest": _implementation_digest(),
        "snapshot_digest": _digest(collections),
        "records": records,
        "counts": counts,
        "all_copies_clean": False,
    }


def inspect_storage(conn: Conn, tenant: uuid.UUID, ward: uuid.UUID) -> dict[str, Any]:
    """Inspect one owner-authorized scope without changing its storage representation.

    The caller must provide a read-only transaction when used as a preflight.
    The full manifest stays inside the maintenance boundary; callers exposing a
    readiness report should project only its fixed statuses and counts.
    """
    check_target(conn, tenant, ward)
    return _scan(conn, tenant, ward)


def _convert(conn: Conn, tenant: uuid.UUID, ward: uuid.UUID) -> int:
    converted = 0
    rows = conn.execute(
        "SELECT * FROM rule_set_version WHERE tenant_id = %s AND ward_id = %s ORDER BY version",
        (tenant, ward),
    ).fetchall()
    for row in rows:
        if _rule_status(conn, row)[0] != "convertible":
            continue
        rules, note, private = pack_version(
            conn,
            tenant,
            ward,
            row["version"],
            row["rules"],
            row["note"],
            public_note=bool(row.get("public_note")),
        )
        written = conn.execute(
            "UPDATE rule_set_version SET rules = %s, note = %s, private_fields = %s "
            "WHERE tenant_id = %s AND ward_id = %s AND version = %s RETURNING *",
            (Jsonb(rules), note, Jsonb(private), tenant, ward, row["version"]),
        ).fetchone()
        if (
            written is None
            or hydrate_version(conn, written, private=True)
            | {"private_fields": row["private_fields"]}
            != row
        ):
            raise MaintenanceError("MAINTENANCE_ROUNDTRIP_FAILED")
        converted += 1
    rows = conn.execute(
        "SELECT * FROM proposal WHERE tenant_id = %s AND ward_id = %s ORDER BY id",
        (tenant, ward),
    ).fetchall()
    for row in rows:
        if _proposal_status(conn, row)[0] != "convertible":
            continue
        packed = proposals.pack_private(conn, row)

        written = conn.execute(
            "UPDATE proposal SET quote = %s, draft = %s, base_entry = %s, preview = %s, "
            "decision_reason = %s, resolved_entry = %s, resolved_preview = %s, "
            "private_fields = %s WHERE tenant_id = %s AND ward_id = %s AND id = %s RETURNING *",
            (
                packed["quote"],
                _json_field(packed["draft"]),
                _json_field(packed["base_entry"]),
                _json_field(packed["preview"]),
                packed["decision_reason"],
                _json_field(packed["resolved_entry"]),
                _json_field(packed["resolved_preview"]),
                _json_field(packed["private_fields"]),
                tenant,
                ward,
                row["id"],
            ),
        ).fetchone()
        if (
            written is None
            or proposals.hydrate_private(conn, written) | {"private_fields": row["private_fields"]}
            != row
        ):
            raise MaintenanceError("MAINTENANCE_ROUNDTRIP_FAILED")
        converted += 1
    return converted


def _json_field(value: Any) -> Jsonb | None:
    return Jsonb(value) if value is not None else None


def main(argv: list[str] | None = None) -> int:
    parser = SafeArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("dry-run", "apply"))
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--ward", required=True)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--confirm-maintenance", action="store_true")
    try:
        args = parser.parse_args(argv)
        dsn = target_dsn()
        try:
            tenant, ward = uuid.UUID(args.tenant), uuid.UUID(args.ward)
        except ValueError:
            raise MaintenanceError("MAINTENANCE_TARGET_REJECTED") from None
        if args.command == "dry-run":
            if args.report is None or args.manifest is not None or args.confirm_maintenance:
                raise MaintenanceError("MAINTENANCE_ARGUMENTS_REQUIRED")
            approved = None
        else:
            if args.manifest is None or not args.confirm_maintenance or args.report is not None:
                raise MaintenanceError("MAINTENANCE_CONFIRMATION_REQUIRED")
            approved = json.loads(args.manifest.read_text(encoding="utf-8"))
        cipher = PrivacyCipher(
            active_key_id=os.environ.get("NSCHED_PRIVACY_ACTIVE_KEY_ID"),
            keys=parse_privacy_keys(os.environ.get("NSCHED_PRIVACY_KEYS_JSON")),
        )
        converted = 0
        with connect_dicts(dsn, privacy=cipher) as conn, conn.transaction():
            if args.command == "dry-run":
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            else:
                conn.execute("SET LOCAL lock_timeout = '5s'")
                # Fixed table order; block concurrent inserts as well as row updates.
                # The operator must stop writers, but correctness does not rely on that.
                conn.execute(
                    trusted(
                        "LOCK TABLE "
                        + ", ".join((*TABLES, "ward"))
                        + " IN SHARE ROW EXCLUSIVE MODE"
                    )
                )
            check_target(conn, tenant, ward)
            report = _scan(conn, tenant, ward)
            if args.command == "apply":
                if report["counts"]["blocked"]:
                    raise MaintenanceError("MAINTENANCE_REVIEW_REQUIRED")
                if approved != report:
                    raise MaintenanceError("MAINTENANCE_MANIFEST_STALE")
                converted = _convert(conn, tenant, ward)
        if args.command == "dry-run":
            assert args.report is not None
            with args.report.open("x", encoding="utf-8") as destination:
                json.dump(report, destination, ensure_ascii=False, indent=2)
                destination.write("\n")
    except MaintenanceError as err:
        print(json.dumps({"status": "rejected", "code": str(err)}))
        return 2
    except ApiError as err:
        print(json.dumps({"status": "rejected", "code": err.code}))
        return 2
    except (OSError, psycopg.Error, ValueError, RuntimeError):
        print(json.dumps({"status": "rejected", "code": "MAINTENANCE_FAILED"}))
        return 2
    print(
        json.dumps(
            {
                "status": "dry_run" if args.command == "dry-run" else "applied",
                "counts": report["counts"],
                "converted": converted,
                "all_copies_clean": False,
            }
        )
    )
    return 2 if report["counts"]["blocked"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
