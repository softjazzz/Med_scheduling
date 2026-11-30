"""Read-only upgrade preparation; no migration, maintenance or service control."""

from __future__ import annotations

import argparse
import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, LiteralString, NoReturn

import psycopg
from psycopg.conninfo import make_conninfo

from nsched_api.db import Conn, connect_dicts
from nsched_api.domain.message_previews import stored_context
from nsched_api.errors import ApiError
from nsched_api.privacy_crypto import PrivacyCipher
from nsched_api.privacy_maintenance import (
    MaintenanceError,
    check_target,
    inspect_storage,
    target_dsn,
)
from nsched_api.settings import parse_privacy_keys

SCHEMA = "nsched-upgrade-preflight/v1"
HEAD_REVISION = "0028"
REVISIONS = frozenset(
    {
        "0007",
        "0008",
        "0009",
        "0010",
        "0011",
        "0012",
        "0013",
        "0014",
        "0015",
        "0016",
        "0017",
        "0018",
        "0019",
        "0020",
        "0021",
        "0022",
        "0023",
        "0024",
        "0025",
        "0026",
        "0027",
        HEAD_REVISION,
    }
)


class PreflightError(Exception):
    """Only fixed codes may cross the CLI boundary."""


class SafeParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise PreflightError("PREFLIGHT_ARGUMENTS_REQUIRED") from None


def _count(conn: Conn, query: LiteralString, params: tuple[Any, ...] = ()) -> int:
    row = conn.execute(query, params).fetchone()
    assert row is not None
    return int(row["n"])


def _check_previews(conn: Conn, tenant: uuid.UUID, ward: uuid.UUID) -> tuple[dict[str, int], int]:
    """Open every reviewed and frozen send envelope of the scope with the configured keyring.

    The maintenance scan does not cover previews. Plaintext never leaves this function;
    an unconfirmed dispatch must be recovered by retrying the same preview, never resent.
    """
    rows = conn.execute(
        "SELECT * FROM ai_message_preview WHERE tenant_id = %s AND ward_id = %s",
        (tenant, ward),
    ).fetchall()
    unreadable = pending = 0
    for row in rows:
        try:
            conn.privacy.open_json(row["payload"], stored_context(row))
            if row["dispatch_payload"] is not None:
                conn.privacy.open_json(
                    row["dispatch_payload"], stored_context(row, "dispatch_payload")
                )
        except ApiError:
            unreadable += 1
        if row["send_started_at"] is not None and row["confirmed_at"] is None:
            pending += 1
    return {"checked": len(rows), "unreadable": unreadable}, pending


def main(argv: list[str] | None = None) -> int:
    parser = SafeParser(description=__doc__)
    parser.add_argument("phase", choices=("before-upgrade", "before-resume"))
    parser.add_argument("--tenant", required=True, type=uuid.UUID)
    parser.add_argument("--ward", required=True, type=uuid.UUID)
    parser.add_argument("--confirm-stopped", required=True, action="store_true")
    parser.add_argument("--report", required=True, type=Path)
    try:
        args = parser.parse_args(argv)
        # Earlier evidence is never replaced; the final exclusive create still guards races.
        if args.report.exists():
            raise PreflightError("PREFLIGHT_REPORT_EXISTS")
        dsn = target_dsn()
        cipher = PrivacyCipher(
            active_key_id=os.environ.get("NSCHED_PRIVACY_ACTIVE_KEY_ID"),
            keys=parse_privacy_keys(os.environ.get("NSCHED_PRIVACY_KEYS_JSON")),
        )
        cipher.assert_can_seal()
        with (
            connect_dicts(
                make_conninfo(dsn, connect_timeout=5, application_name="nsched-upgrade-preflight"),
                privacy=cipher,
            ) as conn,
            conn.transaction(),
        ):
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            conn.execute("SET LOCAL statement_timeout = '5s'")
            check_target(conn, args.tenant, args.ward)
            revisions = conn.execute("SELECT version_num FROM alembic_version").fetchall()
            revision = revisions[0]["version_num"] if len(revisions) == 1 else None
            known = revision in REVISIONS
            blockers = [] if known else ["PREFLIGHT_SCHEMA_UNSUPPORTED"]
            other_clients = _count(
                conn,
                "SELECT count(*) AS n FROM pg_stat_activity WHERE datname=current_database() "
                "AND pid<>pg_backend_pid()",
            )
            if other_clients:
                blockers.append("PREFLIGHT_CONNECTIONS_ACTIVE")
            # Whole database: one worker serves every ward. Reported, never cancelled.
            active_jobs = _count(
                conn, "SELECT count(*) AS n FROM solve_job WHERE status IN ('queued', 'running')"
            )
            has_joint_table = conn.execute(
                "SELECT to_regclass('public.joint_solve_job') IS NOT NULL AS present"
            ).fetchone()
            if has_joint_table and has_joint_table["present"]:
                active_jobs += _count(
                    conn,
                    "SELECT count(*) AS n FROM joint_solve_job "
                    "WHERE status IN ('queued', 'running')",
                )
            if active_jobs:
                blockers.append("PREFLIGHT_JOBS_ACTIVE")
            privacy_checked = False
            counts: dict[str, int] = {}
            previews: dict[str, int] = {}
            dispatch_pending = legacy_sessions = 0
            if args.phase == "before-resume" and known:
                if revision != HEAD_REVISION:
                    blockers.append("PREFLIGHT_SCHEMA_UPGRADE_REQUIRED")
                else:
                    inspection = inspect_storage(conn, args.tenant, args.ward)
                    privacy_checked = True
                    counts = inspection["counts"]
                    if counts["convertible"]:
                        blockers.append("PRIVACY_MAINTENANCE_REQUIRED")
                    if counts["blocked"]:
                        blockers.append("PRIVACY_REVIEW_REQUIRED")
                    previews, dispatch_pending = _check_previews(conn, args.tenant, args.ward)
                    if previews["unreadable"]:
                        blockers.append("PRIVACY_DATA_UNAVAILABLE")
                    if dispatch_pending:
                        blockers.append("PREFLIGHT_SEND_RECOVERY_REQUIRED")
                    legacy_sessions = _count(
                        conn,
                        "SELECT count(*) AS n FROM ai_session "
                        "WHERE tenant_id = %s AND ward_id = %s AND privacy_version = 0",
                        (args.tenant, args.ward),
                    )
            ready = not blockers
            report = {
                "schema": SCHEMA,
                "phase": args.phase,
                "status": "ready" if ready else "blocked",
                "revision": revision if known else "unrecognized",
                "tenant": str(args.tenant),
                "ward": str(args.ward),
                "checked_at": datetime.now(UTC).isoformat(),
                "can_upgrade": ready and args.phase == "before-upgrade",
                "can_resume": ready and args.phase == "before-resume",
                "privacy_checked": privacy_checked,
                "counts": counts,
                "previews": previews,
                "dispatch_pending": dispatch_pending,
                "legacy_sessions": legacy_sessions,
                "other_clients": other_clients,
                "active_jobs": active_jobs,
                "blockers": blockers,
                "all_copies_clean": False,
            }
        with args.report.open("x", encoding="utf-8") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
            output.write("\n")
    except (PreflightError, MaintenanceError) as error:
        print(json.dumps({"status": "rejected", "code": str(error)}))
        return 2
    except ApiError as error:
        print(json.dumps({"status": "rejected", "code": error.code}))
        return 2
    except (OSError, ValueError, RuntimeError, psycopg.Error):
        print(json.dumps({"status": "rejected", "code": "PREFLIGHT_FAILED"}))
        return 2
    print(json.dumps({"status": report["status"], "blockers": report["blockers"]}))
    return 0 if report["status"] == "ready" else 2


if __name__ == "__main__":
    raise SystemExit(main())
