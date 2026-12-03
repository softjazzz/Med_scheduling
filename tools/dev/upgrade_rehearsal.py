"""S23 synthetic upgrade and recovery rehearsal (development only, never a deployment step).

Usage: ``uv run --project api python tools/dev/upgrade_rehearsal.py --report <new file>``

Builds its own temporary PostgreSQL instance from the local binaries (never the 5432
service), fills it with synthetic data only, and checks upgrade, maintenance,
backup/restore, downgrade refusals and send recovery against that instance. Nothing is
read from host business, bridge or privacy configuration: every ``NSCHED_*``/``PG*``
variable except the binary location is dropped first. ``passed`` means only that these
synthetic checks passed; the report always says ``production_ready: false``.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, LiteralString, NoReturn

import psycopg
from alembic import command
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from nsched_api import admin, migrate
from nsched_api.ai.bridge import BridgeError, FakeBridge
from nsched_api.app import create_app
from nsched_api.db import Conn, connect_dicts, trusted
from nsched_api.domain.templates import TEMPLATES
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster, find_bin_dir, free_port
from nsched_api.settings import Settings

SCHEMA = "nsched-upgrade-rehearsal/v1"
PREFIX = "nsched-rehearsal-"
API = "/api/v1"
OLD_KID, NEW_KID = "rehearsal-old", "rehearsal-new"
NOTE = "合成私密备注：护士长手写的排班说明"
QUOTE = "合成原话：S001 希望周末不上夜班"
SOURCE = "rehearsal_source"


class RehearsalError(Exception):
    """A fixed code; library messages never leave the tool."""


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise RehearsalError("REHEARSAL_ARGUMENTS_REQUIRED") from None


@dataclass
class InterruptibleBridge(FakeBridge):
    """Controlled transport. It deduplicates by request id like FakeBridge and can lose the
    reply after a prompt was received. It proves the retry contract only, not real DSH
    durability. Every attempt is recorded before deduplication."""

    lose_reply: bool = False
    attempts: list[tuple[str, str, str, str]] = field(default_factory=list)

    def prompt(self, session_id: str, request_id: str, text: str, context: str) -> None:
        self.attempts.append((session_id, request_id, text, context))
        super().prompt(session_id, request_id, text, context)
        if self.lose_reply:
            raise BridgeError("reply lost")


def _scrub_environment() -> None:
    for name in list(os.environ):
        if name.startswith("PG") or (name.startswith("NSCHED_") and name != "NSCHED_PG_BIN"):
            del os.environ[name]


def _keys_json(keys: dict[str, bytes]) -> str:
    return json.dumps({kid: base64.b64encode(key).decode("ascii") for kid, key in keys.items()})


class Rehearsal:
    def __init__(self, root: Path) -> None:
        self.root = root
        port = free_port()
        if port == 5432:
            raise RehearsalError("REHEARSAL_PORT_REJECTED")
        self.cluster = LocalCluster(root / "pg", port, find_bin_dir(), fast=True)
        self.checks: list[dict[str, str]] = []
        self.downgrades: dict[str, str] = {}
        self.observed: dict[str, Any] = {}
        self.stage = "start"
        self.old_key, self.new_key = os.urandom(32), os.urandom(32)
        self.bridge = InterruptibleBridge()
        self.ids: dict[str, Any] = {}

    # -- plumbing --------------------------------------------------------------------------

    def check(self, name: str, ok: bool) -> None:
        self.checks.append({"name": name, "status": "passed" if ok else "failed"})

    def dsn(self, db: str, role: str = OWNER_ROLE) -> str:
        return self.cluster.dsn(role, db)

    def connect(self, db: str) -> Conn:
        return connect_dicts(self.dsn(db))

    def rows(self, db: str, query: LiteralString, params: tuple[Any, ...] = ()) -> list[Any]:
        with self.connect(db) as conn:
            return conn.execute(query, params).fetchall()

    def fingerprint(self, db: str) -> str:
        """Every row of the tables that hold private or immutable business data."""
        parts = []
        for table in ("rule_set_version", "proposal", "ai_session", "ward", "alembic_version"):
            with self.connect(db) as conn:
                rows = conn.execute(
                    trusted(f"SELECT row_to_json(t)::text AS r FROM {table} t ORDER BY 1")
                ).fetchall()
            parts.append([r["r"] for r in rows])
        return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()

    def tool(self, module: str, args: list[str], db: str, keys: dict[str, bytes], active: str):
        env = dict(os.environ)
        env.update(
            NSCHED_OWNER_DSN=self.dsn(db),
            NSCHED_PRIVACY_ACTIVE_KEY_ID=active,
            NSCHED_PRIVACY_KEYS_JSON=_keys_json(keys),
        )
        result = subprocess.run(
            [sys.executable, "-m", module, *args],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        try:
            out = json.loads(result.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            out = {}
        return result.returncode, out

    def preflight(self, db: str, keys: dict[str, bytes], active: str, name: str) -> dict[str, Any]:
        tenant, ward = self.ids["tenant"], self.ids["ward"]
        path = self.root / f"preflight-{name}.json"
        self.tool(
            "nsched_api.upgrade_preflight",
            ["before-resume", "--tenant", str(tenant), "--ward", str(ward), "--confirm-stopped"]
            + ["--report", str(path)],
            db,
            keys,
            active,
        )
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def maintain(self, db: str, name: str, manifest: Path | None = None) -> tuple[int, dict]:
        scope = ["--tenant", str(self.ids["tenant"]), "--ward", str(self.ids["ward"])]
        keys = {OLD_KID: self.old_key}
        if manifest is None:
            manifest = self.root / f"manifest-{name}.json"
            code, _ = self.tool(
                "nsched_api.privacy_maintenance",
                ["dry-run", *scope, "--report", str(manifest)],
                db,
                keys,
                OLD_KID,
            )
            if code != 0:
                return code, {}
        return self.tool(
            "nsched_api.privacy_maintenance",
            ["apply", *scope, "--manifest", str(manifest), "--confirm-maintenance"],
            db,
            keys,
            OLD_KID,
        )

    @contextmanager
    def api(self, db: str, keys: dict[str, bytes], active: str) -> Iterator[TestClient]:
        settings = Settings(
            database_dsn=self.dsn(db, APP_ROLE),
            privacy_active_key_id=active,
            privacy_keys=keys,
        )
        app = create_app(settings)
        app.state.bridge = self.bridge
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client

    def call(
        self,
        client: TestClient,
        who: str,
        method: str,
        path: str,
        body: Any = None,
        key: str | None = None,
    ) -> tuple[int, Any]:
        headers = {"Authorization": f"Bearer {self.ids[who + '_token']}"}
        if method == "POST":
            headers["Idempotency-Key"] = key or str(uuid.uuid4())
        resp = client.request(method, API + path, json=body, headers=headers)
        return resp.status_code, resp.json() if resp.content else None

    # -- stages ----------------------------------------------------------------------------

    def run(self) -> None:
        self.stage = "instance"
        self.cluster.init()
        self.cluster.start()
        self.cluster.create_database(SOURCE)
        self.stage = "upgrade"
        self.upgrade_and_maintain()
        self.stage = "restore"
        self.restore_backups()
        self.stage = "downgrade"
        self.refuse_downgrades()
        self.stage = "send"
        self.recover_send()

    def seed_0007(self, db: str) -> None:
        migrate.upgrade(self.cluster.url(OWNER_ROLE, db), "0007")
        entry = TEMPLATES["apn"]["rules"][0]
        with psycopg.connect(self.dsn(db), autocommit=True) as conn:
            tenant = admin.create_tenant(conn, "合成演练医院")
            ward = admin.create_ward(conn, tenant, "REHEARSAL", "合成演练科室")
            head = admin.create_user(conn, tenant, "合成护士长", "head_nurse", [ward])
            nurse = admin.create_user(conn, tenant, "合成护士", "nurse", [ward])
            self.ids.update(
                tenant=tenant,
                ward=ward,
                head=head,
                head_token=admin.issue_token(conn, head),
                nurse_token=admin.issue_token(conn, nurse),
                legacy_session=uuid.uuid4(),
                proposal=uuid.uuid4(),
            )
            conn.execute(
                "INSERT INTO rule_set_version (tenant_id, ward_id, version, rules, note, "
                "created_by) VALUES (%s, %s, 1, '[]', %s, %s)",
                (tenant, ward, NOTE, head),
            )
            conn.execute("UPDATE ward SET rule_set_version = 1 WHERE id = %s", (ward,))
            conn.execute(
                "INSERT INTO ai_session (id, tenant_id, ward_id, user_id, dsh_session_id) "
                "VALUES (%s, %s, %s, %s, %s)",
                (self.ids["legacy_session"], tenant, ward, head, "legacy-synthetic-session"),
            )
            label = entry["rule"]["business_label"]
            conn.execute(
                "INSERT INTO proposal (id, tenant_id, ward_id, ai_session_id, kind, "
                "target_rule_id, origin, quote, draft, base_version, preview, tool_call_id, "
                "expires_at) VALUES (%s, %s, %s, %s, 'rule.create', %s, 'interview', %s, %s, "
                "1, %s, 'synthetic-call', now() + interval '7 days')",
                (
                    self.ids["proposal"],
                    tenant,
                    ward,
                    self.ids["legacy_session"],
                    entry["rule"]["id"],
                    QUOTE,
                    Jsonb(entry),
                    Jsonb(
                        {
                            "readback": f"新增规则：{label}",
                            "description": label,
                            "before": None,
                            "warnings": [],
                        }
                    ),
                ),
            )

    def identity(self, db: str) -> list[Any]:
        """Business identity that no upgrade, maintenance or restore may rewrite."""
        return self.rows(
            db,
            "SELECT r.version, r.created_by, r.created_at, p.id, p.status, p.base_version, "
            "p.created_at AS proposal_created, p.tool_call_id, p.target_rule_id "
            "FROM rule_set_version r, proposal p ORDER BY r.version",
        )

    def upgrade_and_maintain(self) -> None:
        self.seed_0007(SOURCE)
        before = self.ids["identity"] = self.identity(SOURCE)
        version = self.rows(SOURCE, "SELECT version_num FROM alembic_version")
        self.check("legacy_seeded_0007", version == [{"version_num": "0007"}])
        self.backup(SOURCE, "before-upgrade")
        migrate.upgrade(self.cluster.url(OWNER_ROLE, SOURCE))
        version = self.rows(SOURCE, "SELECT version_num FROM alembic_version")
        self.check("upgraded_to_0033", version == [{"version_num": "0033"}])
        keys = {OLD_KID: self.old_key}
        ward = self.ids["ward"]
        with self.api(SOURCE, keys, OLD_KID) as client:
            rule = self.call(client, "head", "GET", f"/wards/{ward}/rule-set")
            props = self.call(client, "head", "GET", f"/wards/{ward}/ai/proposals")
        self.check(
            "reads_blocked_before_maintenance",
            all(
                status == 503 and body["code"] == "PRIVACY_MIGRATION_REQUIRED"
                for status, body in (rule, props)
            ),
        )
        report = self.preflight(SOURCE, keys, OLD_KID, "before-maintenance")
        self.check(
            "preflight_requires_maintenance",
            report.get("blockers") == ["PRIVACY_MAINTENANCE_REQUIRED"],
        )
        code, out = self.maintain(SOURCE, "source")
        self.check("maintenance_applied", code == 0 and out.get("converted") == 2)
        self.check("business_identity_unchanged", self.identity(SOURCE) == before)
        with self.api(SOURCE, keys, OLD_KID) as client:
            rule = self.call(client, "head", "GET", f"/wards/{ward}/rule-set")
            props = self.call(client, "head", "GET", f"/wards/{ward}/ai/proposals")
            reader = [
                self.call(client, "nurse", "GET", f"/wards/{ward}/rule-set"),
                self.call(client, "nurse", "GET", f"/wards/{ward}/ai/proposals"),
            ]
            legacy = self.call(
                client,
                "head",
                "POST",
                f"/wards/{ward}/ai/sessions/{self.ids['legacy_session']}/message-previews",
                {"text": "S001 下周三休息"},
            )
        self.check(
            "authorized_reads_after_maintenance",
            rule[0] == 200
            and rule[1]["note"] == NOTE
            and rule[1]["version"] == 1
            and props[0] == 200
            and [(p["id"], p["quote"]) for p in props[1]] == [(str(self.ids["proposal"]), QUOTE)],
        )
        reader_text = json.dumps([body for _, body in reader], ensure_ascii=False)
        self.check(
            "reader_sees_no_private_text",
            all(status == 200 for status, _ in reader)
            and NOTE not in reader_text
            and QUOTE not in reader_text,
        )
        self.check(
            "legacy_session_send_refused",
            legacy[0] == 409 and legacy[1]["code"] == "AI_SESSION_PRIVACY_UPGRADE_REQUIRED",
        )
        report = self.preflight(SOURCE, keys, OLD_KID, "after-maintenance")
        self.check("preflight_ready_after_maintenance", report.get("status") == "ready")

    def reads(self, db: str, keys: dict[str, bytes]) -> list[tuple[int, Any]]:
        ward = self.ids["ward"]
        with self.api(db, keys, NEW_KID if NEW_KID in keys else OLD_KID) as client:
            return [
                self.call(client, "head", "GET", f"/wards/{ward}/rule-set"),
                self.call(client, "head", "GET", f"/wards/{ward}/ai/proposals"),
            ]

    def restore_backups(self) -> None:
        source = self.fingerprint(SOURCE)
        dump = self.backup(SOURCE, "after-maintenance")
        restored = "rehearsal_restored"
        self.restore(dump, restored)
        version = self.rows(restored, "SELECT version_num FROM alembic_version")
        self.check("backup_restored_to_new_database", version == [{"version_num": "0033"}])
        self.check("restored_storage_identical", self.fingerprint(restored) == source)
        self.check("source_unchanged_by_restore", self.fingerprint(SOURCE) == source)

        # Key rotation after restore: a new active key, the old one kept only for reading.
        (rule, props) = self.reads(restored, {NEW_KID: self.new_key, OLD_KID: self.old_key})
        self.check(
            "restored_reads_with_historical_key",
            rule[0] == 200
            and rule[1]["note"] == NOTE
            and props[0] == 200
            and [p["quote"] for p in props[1]] == [QUOTE],
        )
        missing = self.reads(restored, {NEW_KID: self.new_key})
        self.check(
            "missing_historical_key_refused",
            all(s == 503 and b["code"] == "PRIVACY_KEY_UNAVAILABLE" for s, b in missing),
        )
        wrong = self.reads(restored, {NEW_KID: self.new_key, OLD_KID: os.urandom(32)})
        self.check(
            "wrong_key_refused",
            all(s == 503 and b["code"] == "PRIVACY_DATA_UNAVAILABLE" for s, b in wrong),
        )

        old = "rehearsal_old"
        self.restore(self.root / "before-upgrade.dump", old)
        plain = self.rows(old, "SELECT r.note, p.quote FROM rule_set_version r, proposal p")
        version = self.rows(old, "SELECT version_num FROM alembic_version")
        self.check(
            "old_backup_restored_as_0007",
            version == [{"version_num": "0007"}]
            and plain == [{"note": NOTE, "quote": QUOTE}]
            and self.identity(old) == self.ids["identity"],
        )
        migrate.upgrade(self.cluster.url(OWNER_ROLE, old))
        unchanged = self.fingerprint(old)
        code, out = self.maintain(old, "old", manifest=self.root / "manifest-source.json")
        self.check(
            "foreign_manifest_refused",
            code == 2
            and out.get("code") == "MAINTENANCE_MANIFEST_STALE"
            and self.fingerprint(old) == unchanged,
        )
        code, out = self.maintain(old, "old")
        self.check("fresh_dry_run_allows_maintenance", code == 0 and out.get("converted") == 2)

    # Each stateful downgrade runs on its own restored copy holding exactly that state.
    # Stateless steps used to reach it are ordinary migrations, covered by migration tests.

    def downgrade(self, db: str, revision: str) -> bool:
        try:
            command.downgrade(migrate.config(self.cluster.url(OWNER_ROLE, db)), revision)
        except Exception:  # the migration's own guard raises; its message stays inside
            return False
        return True

    def refused(self, db: str, label: str, target: str, kept: LiteralString) -> None:
        before = self.rows(db, "SELECT version_num FROM alembic_version")
        state = self.rows(db, kept)
        ok = (
            not self.downgrade(db, target)
            and self.rows(db, "SELECT version_num FROM alembic_version") == before
            and self.rows(db, kept) == state
            and bool(state)
        )
        self.downgrades[label] = "refused_and_kept" if ok else "not_refused"

    def refuse_downgrades(self) -> None:
        maintained = self.root / "after-maintenance.dump"
        t, w = self.ids["tenant"], self.ids["ward"]
        session, proposal, head = self.ids["legacy_session"], self.ids["proposal"], self.ids["head"]

        db = "rehearsal_down_0033_clean"
        self.restore(maintained, db)
        down_0033_ok = (
            self.downgrade(db, "0032")
            and self.rows(db, "SELECT version_num FROM alembic_version")
            == [{"version_num": "0032"}]
            and self.rows(
                db,
                "SELECT to_regclass('public.leave_request') AS lr, "
                "to_regclass('public.support_ward_request') AS swr",
            )
            == [{"lr": None, "swr": None}]
        )
        self.check("downgrade_0033_to_0032_lossless", down_0033_ok)

        db = "rehearsal_down_0033_stateful"
        self.restore(maintained, db)
        with self.connect(db) as conn:
            conn.execute(
                "UPDATE ward SET swap_auto_approve_enabled = true WHERE id = %s",
                (w,),
            )
        self.refused(
            db,
            "0033->0032",
            "0032",
            "SELECT swap_auto_approve_enabled FROM ward WHERE swap_auto_approve_enabled",
        )

        db = "rehearsal_down_0032_clean"
        self.restore(maintained, db)
        down_0032_ok = self.downgrade(db, "0031") and self.rows(
            db, "SELECT version_num FROM alembic_version"
        ) == [{"version_num": "0031"}]
        self.check("downgrade_0032_to_0031_lossless", down_0032_ok)

        db = "rehearsal_down_0032_stateful"
        self.restore(maintained, db)
        if self.downgrade(db, "0032"):
            dup_staff_id, dup_ward_id, dup_period_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
            with self.connect(db) as conn:
                conn.execute(
                    "INSERT INTO external_support_billed_state "
                    "(tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id, "
                    "work_date, original_month, effective_source_version, effective_shift_code, "
                    "effective_is_night, effective_workload_minutes, "
                    "effective_performance_minutes, had_zero_delta_transition) VALUES "
                    "(%s, %s, %s, %s, %s, '2026-08-31', '2026-08', 2, '', false, 0, 0, false), "
                    "(%s, %s, %s, %s, %s, '2026-08-31', '2026-09', 2, 'N', true, 600, 600, false)",
                    (
                        t,
                        w,
                        dup_staff_id,
                        dup_ward_id,
                        dup_period_id,
                        t,
                        w,
                        dup_staff_id,
                        dup_ward_id,
                        dup_period_id,
                    ),
                )
            self.refused(
                db,
                "0032->0031",
                "0031",
                "SELECT original_month, effective_shift_code "
                "FROM external_support_billed_state ORDER BY original_month",
            )

        db = "rehearsal_down_0031_clean"
        self.restore(maintained, db)
        down_0031_ok = (
            self.downgrade(db, "0030")
            and self.rows(db, "SELECT version_num FROM alembic_version")
            == [{"version_num": "0030"}]
            and not self.rows(
                db,
                "SELECT proname FROM pg_proc WHERE proname = 'staff_lineage_lock_key'",
            )
            and self.rows(
                db,
                "SELECT to_regclass('public.external_support_billed_state') AS tbl",
            )
            == [{"tbl": None}]
        )
        self.check("downgrade_0031_to_0030_lossless", down_0031_ok)

        db = "rehearsal_down_0031_stateful"
        self.restore(maintained, db)
        if self.downgrade(db, "0031"):
            with self.connect(db) as conn:
                conn.execute(
                    "INSERT INTO external_support_billed_state "
                    "(tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id, "
                    "work_date, original_month, effective_source_version, effective_shift_code, "
                    "effective_is_night, effective_workload_minutes, "
                    "effective_performance_minutes, had_zero_delta_transition) VALUES "
                    "(%s, %s, %s, %s, %s, '2026-12-07', '2026-12', 2, 'N', true, 480, 480, true)",
                    (t, w, uuid.uuid4(), uuid.uuid4(), uuid.uuid4()),
                )
            self.refused(
                db,
                "0031->0030",
                "0030",
                "SELECT effective_shift_code, had_zero_delta_transition "
                "FROM external_support_billed_state",
            )

        db = "rehearsal_down_0030"
        self.restore(maintained, db)
        down_0030_ok = (
            self.downgrade(db, "0029")
            and self.rows(db, "SELECT version_num FROM alembic_version")
            == [{"version_num": "0029"}]
            and not self.rows(
                db,
                "SELECT proname FROM pg_proc WHERE proname = "
                "'incoming_support_home_ward_night_governance'",
            )
        )
        self.check("downgrade_0030_to_0029_lossless", down_0030_ok)

        db = "rehearsal_down_0029"
        self.restore(maintained, db)
        down_0029_ok = (
            self.downgrade(db, "0028")
            and self.rows(db, "SELECT version_num FROM alembic_version")
            == [{"version_num": "0028"}]
            and bool(
                self.rows(
                    db,
                    "SELECT proname FROM pg_proc WHERE proname IN "
                    "('published_external_night_audit', 'published_support_staff_night_audit', "
                    "'published_external_night_assignments')",
                )
            )
        )
        self.check("downgrade_0029_to_0028_lossless", down_0029_ok)

        db = "rehearsal_down_0028"
        self.restore(maintained, db)
        down_0028_ok = (
            self.downgrade(db, "0027")
            and self.rows(db, "SELECT version_num FROM alembic_version")
            == [{"version_num": "0027"}]
            and not self.rows(
                db,
                "SELECT proname FROM pg_proc WHERE proname IN "
                "('published_external_night_audit', 'published_support_staff_night_audit')",
            )
            and bool(
                self.rows(
                    db,
                    "SELECT proname FROM pg_proc "
                    "WHERE proname = 'published_external_night_assignments'",
                )
            )
        )
        self.check("downgrade_0028_to_0027_lossless", down_0028_ok)

        db = "rehearsal_down_0027"
        self.restore(maintained, db)
        down_0027_ok = (
            self.downgrade(db, "0026")
            and self.rows(db, "SELECT version_num FROM alembic_version")
            == [{"version_num": "0026"}]
            and not self.rows(
                db,
                "SELECT proname FROM pg_proc WHERE proname IN "
                "('app_department_data_read_ids', 'app_department_data_write_ids', "
                "'sync_external_support_published_hours')",
            )
        )
        self.check("downgrade_0027_to_0026_lossless", down_0027_ok)

        db = "rehearsal_down_0026"
        self.restore(maintained, db)
        down_0026_ok = (
            self.downgrade(db, "0025")
            and self.rows(db, "SELECT version_num FROM alembic_version")
            == [{"version_num": "0025"}]
            and not self.rows(
                db,
                "SELECT indexname FROM pg_indexes "
                "WHERE schemaname = 'public' "
                "AND indexname = 'attendance_punch_record_active_external_punch_uidx'",
            )
            and bool(
                self.rows(
                    db,
                    "SELECT conname FROM pg_constraint "
                    "WHERE conname = 'attendance_punch_record_tenant_id_external_punch_id_key'",
                )
            )
        )
        self.check("downgrade_0026_to_0025_lossless", down_0026_ok)

        db = "rehearsal_down_0025"
        self.restore(maintained, db)
        down_0025_ok = (
            self.downgrade(db, "0024")
            and self.rows(db, "SELECT version_num FROM alembic_version")
            == [{"version_num": "0024"}]
            and not self.rows(
                db,
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'comp_leave_ledger' "
                "AND column_name = 'remaining_minutes'",
            )
        )
        self.check("downgrade_0025_to_0024_lossless", down_0025_ok)

        db = "rehearsal_down_0024"
        self.restore(maintained, db)
        down_0024_ok = (
            self.downgrade(db, "0023")
            and self.rows(db, "SELECT version_num FROM alembic_version")
            == [{"version_num": "0023"}]
            and not self.rows(
                db,
                "SELECT proname FROM pg_proc WHERE proname IN "
                "('app_pregnancy_read_ward_ids', 'app_pregnancy_write_ward_ids', "
                "'app_has_tenant_read_scope', 'app_has_tenant_write_scope', "
                "'guard_bcc_notification_immutable_columns')",
            )
        )
        self.check("downgrade_0024_to_0023_lossless", down_0024_ok)

        db = "rehearsal_down_0023"
        self.restore(maintained, db)
        down_0023_ok = (
            self.downgrade(db, "0022")
            and self.rows(db, "SELECT version_num FROM alembic_version")
            == [{"version_num": "0022"}]
            and not self.rows(
                db,
                "SELECT proname FROM pg_proc WHERE proname IN "
                "('transfer_staff_continuations', 'external_support_staff_profiles')",
            )
        )
        self.check("downgrade_0023_to_0022_lossless", down_0023_ok)

        db = "rehearsal_down_0022"
        self.restore(maintained, db)
        if self.downgrade(db, "0022"):
            batch_id_s38 = uuid.uuid4()
            with self.connect(db) as conn:
                conn.execute(
                    "INSERT INTO integration_delivery_batch "
                    "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
                    "scope_level, scope_id, ward_id, status, created_by) "
                    "VALUES (%s, %s, 'excel_temp_supplement', 'manual_excel', 'rehearsal-s38', "
                    "%s, 'ward', %s, %s, 'completed', %s)",
                    (batch_id_s38, t, hashlib.sha256(b"rehearsal-s38").hexdigest(), w, w, head),
                )
            self.refused(
                db,
                "0022->0021",
                "0021",
                "SELECT id, interface_kind FROM integration_delivery_batch",
            )

        db = "rehearsal_down_0021"
        self.restore(maintained, db)
        if self.downgrade(db, "0021"):
            rule_id_s37 = uuid.uuid4()
            with self.connect(db) as conn:
                conn.execute(
                    "INSERT INTO hours_comp_rule_config "
                    "(id, tenant_id, scope_level, scope_id, ward_id, updated_by) "
                    "VALUES (%s, %s, 'ward', %s, %s, %s)",
                    (rule_id_s37, t, w, w, head),
                )
            self.refused(
                db,
                "0021->0020",
                "0020",
                "SELECT id, comp_mode FROM hours_comp_rule_config",
            )

        db = "rehearsal_down_0020"
        self.restore(maintained, db)
        if self.downgrade(db, "0020"):
            def_id_s36 = uuid.uuid4()
            with self.connect(db) as conn:
                conn.execute(
                    "INSERT INTO oncall_definition "
                    "(id, tenant_id, tier, scope_level, scope_id, ward_id, name, shift_code, "
                    "created_by) "
                    "VALUES (%s, %s, 'standby', 'ward', %s, %s, '合成演练备班', 'SB_REH', %s)",
                    (def_id_s36, t, w, w, head),
                )
            self.refused(
                db,
                "0020->0019",
                "0019",
                "SELECT id, tier FROM oncall_definition",
            )

        db = "rehearsal_down_0019"
        self.restore(maintained, db)
        if self.downgrade(db, "0019"):
            rule_id_s35, notif_id_s35 = uuid.uuid4(), uuid.uuid4()
            with self.connect(db) as conn:
                conn.execute(
                    "INSERT INTO ward_leave_coverage_rule "
                    "(id, tenant_id, ward_id, rule_kind, name, start_date, end_date, created_by) "
                    "VALUES (%s, %s, %s, 'embargo', '合成演练禁休期', "
                    "'2026-12-07', '2026-12-09', %s)",
                    (rule_id_s35, t, w, head),
                )
                conn.execute(
                    "INSERT INTO bcc_notification "
                    "(id, tenant_id, ward_id, recipient_user_id, event_type, ref_type, ref_id, "
                    "title, body, created_by) "
                    "VALUES (%s, %s, %s, %s, 'manual_bcc', 'ward', %s, '合成通知', '合成内容', %s)",
                    (notif_id_s35, t, w, head, str(w), head),
                )
            self.refused(
                db,
                "0019->0018",
                "0018",
                "SELECT r.id AS rule_id, n.id AS notif_id "
                "FROM ward_leave_coverage_rule r, bcc_notification n",
            )

        db = "rehearsal_down_0018"
        self.restore(maintained, db)
        if self.downgrade(db, "0018"):
            dept_id_s33, j_id_s33 = uuid.uuid4(), uuid.uuid4()
            with self.connect(db) as conn:
                conn.execute(
                    "INSERT INTO department (id, tenant_id, code, name) "
                    "VALUES (%s, %s, 'DEPT_S33_REH', '合成演练大科S33')",
                    (dept_id_s33, t),
                )
                conn.execute(
                    "INSERT INTO joint_solve_job "
                    "(id, tenant_id, department_id, start_date, end_date, split_mode, fingerprint, "
                    "problem, requested_by) "
                    "VALUES (%s, %s, %s, '2026-12-07', '2026-12-20', 'fortnight_split', 'fp', "
                    "'{}', %s)",
                    (j_id_s33, t, dept_id_s33, head),
                )
            self.refused(
                db,
                "0018->0017",
                "0017",
                "SELECT id, split_mode FROM joint_solve_job",
            )

        db = "rehearsal_down_0017"
        self.restore(maintained, db)
        if self.downgrade(db, "0017"):
            dept_id, j_id = uuid.uuid4(), uuid.uuid4()
            with self.connect(db) as conn:
                conn.execute(
                    "INSERT INTO department (id, tenant_id, code, name) "
                    "VALUES (%s, %s, 'DEPT_S32_REH', '合成演练大科S32')",
                    (dept_id, t),
                )
                conn.execute(
                    "INSERT INTO joint_solve_job "
                    "(id, tenant_id, department_id, start_date, end_date, fingerprint, problem, "
                    "requested_by) VALUES (%s, %s, %s, '2026-12-07', '2026-12-13', 'fp', '{}', %s)",
                    (j_id, t, dept_id, head),
                )
            self.refused(
                db,
                "0017->0016",
                "0016",
                "SELECT id, status FROM joint_solve_job",
            )

        db = "rehearsal_down_0016"
        self.restore(maintained, db)
        if self.downgrade(db, "0016"):
            period_id, rv_id, appr_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
            with self.connect(db) as conn:
                conn.execute(
                    "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date, "
                    "roster_version, approval_required) "
                    "VALUES (%s, %s, %s, '2026-12-07', '2026-12-13', 1, true)",
                    (period_id, t, w),
                )
                conn.execute(
                    "INSERT INTO roster_version (id, tenant_id, ward_id, period_id, version, "
                    "source, cells, rule_set_version, config_version, requests_version, "
                    "hard_violations, publishable) "
                    "VALUES (%s, %s, %s, %s, 1, 'manual', '{}', 1, 1, 0, 0, true)",
                    (rv_id, t, w, period_id),
                )
                conn.execute(
                    "INSERT INTO roster_approval (id, tenant_id, ward_id, period_id, "
                    "roster_version, rule_set_version, config_version, requests_version, "
                    "status, submitted_by) "
                    "VALUES (%s, %s, %s, %s, 1, 1, 1, 0, 'pending_approval', %s)",
                    (appr_id, t, w, period_id, head),
                )
            self.refused(
                db,
                "0016->0015",
                "0015",
                "SELECT id, status FROM roster_approval",
            )

        db = "rehearsal_down_0015"
        self.restore(maintained, db)
        down_0015_ok = (
            self.downgrade(db, "0014")
            and self.rows(db, "SELECT version_num FROM alembic_version")
            == [{"version_num": "0014"}]
            and not self.rows(
                db,
                "SELECT proname FROM pg_proc WHERE proname IN "
                "('effective_ward_restriction_windows', 'published_external_night_assignments')",
            )
        )
        self.check("downgrade_0015_to_0014_lossless", down_0015_ok)

        db = "rehearsal_down_0014"
        self.restore(maintained, db)
        if self.downgrade(db, "0014"):
            tmpl_id, gov_id = uuid.uuid4(), uuid.uuid4()
            with self.connect(db) as conn:
                conn.execute(
                    "INSERT INTO hospital_shift_template "
                    "(id, tenant_id, code, display_name, state, paid_minutes) "
                    "VALUES (%s, %s, 'TMPL_REHEARSAL', '合成演练模板', 'work', 480)",
                    (tmpl_id, t),
                )
                conn.execute(
                    "INSERT INTO rule_governance_switch "
                    "(id, tenant_id, scope_level, scope_id, night_interval_hours) "
                    "VALUES (%s, %s, 'tenant', %s, 48)",
                    (gov_id, t, t),
                )
            self.refused(
                db,
                "0014->0013",
                "0013",
                "SELECT h.id AS tmpl_id, g.id AS gov_id "
                "FROM hospital_shift_template h, rule_governance_switch g",
            )

        db = "rehearsal_down_0013"
        self.restore(maintained, db)
        if self.downgrade(db, "0013"):
            dept_id, staff_id, preg_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
            with self.connect(db) as conn:
                conn.execute(
                    "INSERT INTO department (id, tenant_id, code, name) "
                    "VALUES (%s, %s, 'DEPT_REHEARSAL', '合成演练大科')",
                    (dept_id, t),
                )
                conn.execute(
                    "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
                    "VALUES (%s, %s, %s, 'S901', 'E9001', '合成演练护士')",
                    (staff_id, t, w),
                )
                conn.execute(
                    "INSERT INTO staff_pregnancy_lactation "
                    "(id, tenant_id, ward_id, staff_id, status_type, start_date, end_date, "
                    "recorded_by) VALUES "
                    "(%s, %s, %s, %s, 'pregnancy', '2026-11-01', '2027-03-01', %s)",
                    (preg_id, t, w, staff_id, head),
                )
            self.refused(
                db,
                "0013->0012",
                "0012",
                "SELECT d.id AS dept_id, p.id AS preg_id "
                "FROM department d, staff_pregnancy_lactation p",
            )

        db = "rehearsal_down_0012"
        self.restore(maintained, db)
        if self.downgrade(db, "0012"):
            period_id, rv_id = uuid.uuid4(), uuid.uuid4()
            with self.connect(db) as conn:
                conn.execute(
                    "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date) "
                    "VALUES (%s, %s, %s, '2026-12-07', '2026-12-13')",
                    (period_id, t, w),
                )
                conn.execute(
                    "INSERT INTO roster_version (id, tenant_id, ward_id, period_id, version, "
                    "source, cells, rule_set_version, config_version, requests_version, "
                    "hard_violations, publishable, assignments, has_multi_assignments) "
                    "VALUES (%s, %s, %s, %s, 1, 'manual', '{}', 1, 1, 0, 0, true, %s, true)",
                    (
                        rv_id,
                        t,
                        w,
                        period_id,
                        Jsonb([{"staff": "S001", "date": "2026-12-07", "slot": "standby"}]),
                    ),
                )
            self.refused(
                db,
                "0012->0011",
                "0011",
                "SELECT id, assignments FROM roster_version WHERE has_multi_assignments",
            )

        db = "rehearsal_down_0012_single_primary"
        self.restore(maintained, db)
        if self.downgrade(db, "0012"):
            p_sp, rv_sp = uuid.uuid4(), uuid.uuid4()
            native_aid = str(uuid.uuid4())
            with self.connect(db) as conn:
                conn.execute(
                    "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date) "
                    "VALUES (%s, %s, %s, '2026-12-14', '2026-12-20')",
                    (p_sp, t, w),
                )
                conn.execute(
                    "INSERT INTO roster_version (id, tenant_id, ward_id, period_id, version, "
                    "source, cells, rule_set_version, config_version, requests_version, "
                    "hard_violations, publishable, assignments, has_multi_assignments) "
                    "VALUES (%s, %s, %s, %s, 1, 'manual', '{\"S001\":[\"A\"]}', 1, 1, 0, 0, true, "
                    "%s, false)",
                    (
                        rv_sp,
                        t,
                        w,
                        p_sp,
                        Jsonb(
                            [
                                {
                                    "assignment_id": native_aid,
                                    "staff": "S001",
                                    "date": "2026-12-14",
                                    "slot": "primary",
                                    "shift_code": "A",
                                }
                            ]
                        ),
                    ),
                )
            sp_before = self.rows(db, "SELECT version_num FROM alembic_version")
            sp_state = self.rows(
                db,
                "SELECT id, assignments FROM roster_version WHERE id = %s",
                (rv_sp,),
            )
            sp_ok = (
                not self.downgrade(db, "0011")
                and self.rows(db, "SELECT version_num FROM alembic_version") == sp_before
                and self.rows(
                    db,
                    "SELECT id, assignments FROM roster_version WHERE id = %s",
                    (rv_sp,),
                )
                == sp_state
            )
            self.check("downgrade_0012_single_primary_persistent_id_refused", sp_ok)

        db = "rehearsal_down_0010"
        self.restore(maintained, db)
        if self.downgrade(db, "0010"):
            with self.connect(db) as conn:
                conn.execute(
                    "INSERT INTO ai_event (id, tenant_id, ai_session_id, proposal_id, status, "
                    "request_id, suppressed_at) VALUES (%s, %s, %s, %s, 'pending', %s, now())",
                    (uuid.uuid4(), t, session, proposal, f"wake_{uuid.uuid4().hex}"),
                )
            self.refused(
                db, "0010->0009", "0009", "SELECT id, suppressed_at FROM ai_event ORDER BY id"
            )

        db = "rehearsal_down_0009"
        self.restore(maintained, db)
        if self.downgrade(db, "0009"):
            with self.connect(db) as conn:
                conn.execute(
                    "INSERT INTO ai_message_preview (id, tenant_id, ward_id, user_id, "
                    "ai_session_id, payload, expires_at) VALUES (%s, %s, %s, %s, %s, %s, now())",
                    (uuid.uuid4(), t, w, head, session, Jsonb({"synthetic": True})),
                )
            self.refused(db, "0009->0008", "0008", "SELECT id, payload FROM ai_message_preview")

        db = "rehearsal_down_0008"
        self.restore(maintained, db)
        if self.downgrade(db, "0008"):
            self.refused(
                db,
                "0008->0007",
                "0007",
                "SELECT version, private_fields FROM rule_set_version "
                "WHERE private_fields IS NOT NULL",
            )

    def recover_send(self) -> None:
        keys = {OLD_KID: self.old_key}
        ward, key = self.ids["ward"], str(uuid.uuid4())
        base = f"/wards/{ward}/ai/sessions"
        with self.api(SOURCE, keys, OLD_KID) as client:
            _, session = self.call(client, "head", "POST", base)
            sid = session["id"]
            _, preview = self.call(
                client,
                "head",
                "POST",
                f"{base}/{sid}/message-previews",
                {"text": "S001 下周三休息"},
            )
            pid = preview["id"]
            self.bridge.lose_reply = True
            try:
                lost = self.call(
                    client, "head", "POST", f"{base}/{sid}/messages", {"preview_id": pid}, key
                )
            finally:
                self.bridge.lose_reply = False
        dsh = self.rows(SOURCE, "SELECT dsh_session_id FROM ai_session WHERE id = %s", (sid,))
        dsh_id = dsh[0]["dsh_session_id"]
        state_sql: LiteralString = (
            "SELECT send_started_at IS NOT NULL AS started, confirmed_at IS NOT NULL AS done, "
            "claim_token IS NULL AS released, dispatch_payload FROM ai_message_preview "
            "WHERE id = %s"
        )
        state = self.rows(SOURCE, state_sql, (pid,))

        def user_turns() -> int:
            return sum(m.role == "user" for m in self.bridge.sessions[dsh_id].messages)

        self.check(
            "send_interrupted_after_receipt",
            lost[0] == 503
            and lost[1]["code"] == "AI_UNAVAILABLE"
            and user_turns() == 1
            and [(s["started"], s["done"], s["released"]) for s in state] == [(True, False, True)],
        )
        dump = self.backup(SOURCE, "interrupted-send")
        down = "rehearsal_down_0011"
        self.restore(dump, down)
        if self.downgrade(down, "0011"):
            self.refused(
                down,
                "0011->0010",
                "0010",
                "SELECT id, dispatch_payload FROM ai_message_preview "
                "WHERE send_started_at IS NOT NULL",
            )

        copy = "rehearsal_send"
        self.restore(dump, copy)
        report = self.preflight(copy, keys, OLD_KID, "interrupted-send")
        self.check(
            "preflight_requires_send_recovery",
            "PREFLIGHT_SEND_RECOVERY_REQUIRED" in report.get("blockers", [])
            and report.get("dispatch_pending") == 1,
        )
        with self.api(copy, keys, OLD_KID) as client:  # the client retries with the same key
            retried = self.call(
                client, "head", "POST", f"{base}/{sid}/messages", {"preview_id": pid}, key
            )
        after = self.rows(copy, state_sql, (pid,))
        sent = [a[1:] for a in self.bridge.attempts if a[0] == dsh_id]
        self.check(
            "send_recovered_once",
            retried[0] == 202
            and user_turns() == 1
            and len(sent) == 2
            and sent[0] == sent[1]
            and sent[0][0] == f"user_preview_{pid}"
            and [(s["done"], s["released"]) for s in after] == [(True, True)]
            and after[0]["dispatch_payload"] == state[0]["dispatch_payload"],
        )
        report = self.preflight(copy, keys, OLD_KID, "after-recovery")
        blockers = report.get("blockers")
        self.observed["preflight_after_recovery"] = blockers
        self.check(
            "recovery_cleared_send_blocker",
            isinstance(blockers, list) and "PREFLIGHT_SEND_RECOVERY_REQUIRED" not in blockers,
        )

    def restore(self, dump: Path, db: str) -> None:
        self.cluster.create_database(db)
        result = subprocess.run(
            [
                str(self.cluster.bin_dir / "pg_restore"),
                *("-h", "127.0.0.1", "-p", str(self.cluster.port), "-U", OWNER_ROLE),
                *("-d", db, "--exit-on-error", str(dump)),
            ],
            capture_output=True,
            timeout=120,
        )
        if result.returncode != 0:
            raise RehearsalError("REHEARSAL_RESTORE_FAILED")

    def backup(self, db: str, name: str) -> Path:
        path = self.root / f"{name}.dump"
        result = subprocess.run(
            [
                str(self.cluster.bin_dir / "pg_dump"),
                *("-h", "127.0.0.1", "-p", str(self.cluster.port), "-U", OWNER_ROLE),
                *("-Fc", "-f", str(path), db),
            ],
            capture_output=True,
            timeout=120,
        )
        if result.returncode != 0:
            raise RehearsalError("REHEARSAL_BACKUP_FAILED")
        return path

    # -- cleanup ---------------------------------------------------------------------------

    def cleanup(self) -> str:
        """Stop our own server first; a directory still in use is kept, never deleted."""
        try:
            if self.cluster.initialised and self.cluster.is_running():
                self.cluster.stop()
        except (subprocess.SubprocessError, OSError):
            return "kept_running"
        if self.cluster.initialised and self.cluster.is_running():
            return "kept_running"
        root = self.root.resolve()
        if root.parent != Path(tempfile.gettempdir()).resolve() or not root.name.startswith(PREFIX):
            return "kept_unverified"
        try:
            shutil.rmtree(root)
        except OSError:
            return "kept_locked"
        return "removed"


def main(argv: list[str] | None = None) -> int:
    parser = Parser(description=__doc__)
    parser.add_argument("--report", required=True, type=Path)
    try:
        args = parser.parse_args(argv)
        if args.report.exists():
            raise RehearsalError("REHEARSAL_REPORT_EXISTS")
    except RehearsalError as err:
        print(json.dumps({"status": "rejected", "code": str(err)}))
        return 2
    _scrub_environment()
    root = Path(tempfile.mkdtemp(prefix=PREFIX))
    error: str | None = None
    rehearsal: Rehearsal | None = None
    try:
        rehearsal = Rehearsal(root)
        rehearsal.run()
    except RehearsalError as err:
        error = str(err)
    except Exception as err:  # fixed type name only; library messages stay inside
        error = f"REHEARSAL_FAILED:{type(err).__name__}"
    finally:
        cleanup = rehearsal.cleanup() if rehearsal is not None else "kept_unverified"
    checks = rehearsal.checks if rehearsal is not None else []
    passed = error is None and bool(checks) and all(c["status"] == "passed" for c in checks)
    report = {
        "schema": SCHEMA,
        "status": "passed" if passed else "failed",
        "error": error,
        "failed_stage": None if error is None or rehearsal is None else rehearsal.stage,
        "instance": {
            "root": str(root),
            "port": rehearsal.cluster.port if rehearsal is not None else None,
        },
        "checks": checks,
        "downgrades": rehearsal.downgrades if rehearsal is not None else {},
        "observed": rehearsal.observed if rehearsal is not None else {},
        "cleanup": cleanup,
        "production_ready": False,
        "all_copies_clean": False,
        "limits": [
            "synthetic data and a temporary instance only",
            "controlled bridge: request-id retry contract, not real DSH durability",
            "no real backup custody, deployment or pilot evidence",
        ],
    }
    with args.report.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write("\n")
    failed = [c["name"] for c in checks if c["status"] != "passed"]
    print(json.dumps({"status": report["status"], "error": error, "failed": failed}))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
