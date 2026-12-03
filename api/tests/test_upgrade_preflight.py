"""S23: public preflight CLI on fresh synthetic PostgreSQL targets only."""

import base64
import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from psycopg.types.json import Jsonb
from upgrade_fixture import APP_ROLE, UpgradeDatabase, isolated_env, preflight, upgrade_database

from nsched_api import migrate, upgrade_preflight
from nsched_api.db import connect_dicts
from nsched_api.domain.message_previews import stored_context
from nsched_api.domain.rule_privacy import pack_version
from nsched_api.pgcluster import OWNER_ROLE
from nsched_api.privacy_crypto import PrivacyCipher

__all__ = ["upgrade_database"]

GOOD_ARGS = [
    "--tenant",
    str(uuid.uuid4()),
    "--ward",
    str(uuid.uuid4()),
    "--confirm-stopped",
]


@pytest.fixture
def no_connection(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Capture the connection boundary: rejected input must never reach it."""
    attempts: list[str] = []

    def refuse(dsn: str, **_: object) -> None:
        attempts.append(dsn)
        raise AssertionError("preflight connected although the input was rejected")

    monkeypatch.setattr(upgrade_preflight, "connect_dicts", refuse)
    for name in ("NSCHED_OWNER_DSN", "NSCHED_PRIVACY_ACTIVE_KEY_ID", "NSCHED_PRIVACY_KEYS_JSON"):
        monkeypatch.delenv(name, raising=False)
    return attempts


def _rejected(capsys: pytest.CaptureFixture[str], code: str) -> None:
    out = capsys.readouterr().out
    assert json.loads(out) == {"status": "rejected", "code": code}


@pytest.mark.parametrize(
    "dsn",
    [
        "",
        "host=127.0.0.1 port=5432 user=nsched_owner dbname=nsched",
        "host=127.0.0.1 user=nsched_owner dbname=nsched",
        "host=127.0.0.1 port=6543 user=nsched_app dbname=nsched",
        "host=127.0.0.1,127.0.0.2 port=6543 user=nsched_owner dbname=nsched",
    ],
)
def test_unsafe_targets_are_rejected_before_any_connection(
    no_connection: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    dsn: str,
) -> None:
    monkeypatch.setenv("NSCHED_OWNER_DSN", dsn)
    report = tmp_path / "r.json"
    assert upgrade_preflight.main(["before-upgrade", *GOOD_ARGS, "--report", str(report)]) == 2
    _rejected(capsys, "MAINTENANCE_TARGET_REJECTED")
    assert no_connection == [] and not report.exists()


@pytest.mark.parametrize(
    "argv",
    [
        ["before-upgrade", "--tenant", str(uuid.uuid4()), "--ward", str(uuid.uuid4())],
        ["after-upgrade", *GOOD_ARGS],
        [
            "before-upgrade",
            "--tenant",
            "not-a-uuid",
            "--ward",
            str(uuid.uuid4()),
            "--confirm-stopped",
        ],
        ["before-upgrade", *GOOD_ARGS, "--unexpected"],
    ],
)
def test_invalid_arguments_and_missing_stop_confirmation_never_connect(
    no_connection: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    argv: list[str],
) -> None:
    monkeypatch.setenv("NSCHED_OWNER_DSN", "host=127.0.0.1 port=6543 user=nsched_owner dbname=x")
    report = tmp_path / "r.json"
    assert upgrade_preflight.main([*argv, "--report", str(report)]) == 2
    _rejected(capsys, "PREFLIGHT_ARGUMENTS_REQUIRED")
    assert no_connection == [] and not report.exists()


def test_an_existing_report_is_kept_and_checked_before_connecting(
    no_connection: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("NSCHED_OWNER_DSN", "host=127.0.0.1 port=6543 user=nsched_owner dbname=x")
    report = tmp_path / "r.json"
    report.write_text("earlier evidence\n", encoding="utf-8")
    assert upgrade_preflight.main(["before-upgrade", *GOOD_ARGS, "--report", str(report)]) == 2
    _rejected(capsys, "PREFLIGHT_REPORT_EXISTS")
    assert no_connection == []
    assert report.read_text(encoding="utf-8") == "earlier evidence\n"


def test_a_ward_outside_the_tenant_is_rejected_without_a_report(
    upgrade_database: UpgradeDatabase, tmp_path: Path
) -> None:
    db = upgrade_database
    other = UpgradeDatabase(db.cluster, db.name, db.tenant, uuid.uuid4(), db.user)
    path = tmp_path / "scope.json"
    result = preflight(other, "before-upgrade", path, env=isolated_env(db))
    assert result.returncode == 2
    assert json.loads(result.stdout) == {
        "status": "rejected",
        "code": "MAINTENANCE_TARGET_NOT_FOUND",
    }
    assert not path.exists()


def _seed_job(db: UpgradeDatabase, status: str) -> uuid.UUID:
    period, solve_input, job = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with psycopg.connect(db.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date) "
            "VALUES (%s, %s, %s, '2026-12-01', '2026-12-31')",
            (period, db.tenant, db.ward),
        )
        conn.execute(
            "INSERT INTO solve_input (id, tenant_id, ward_id, period_id, fingerprint, problem, "
            "rule_set_version, config_version, requests_version) "
            "VALUES (%s, %s, %s, %s, 'synthetic', '{}', 0, 0, 0)",
            (solve_input, db.tenant, db.ward, period),
        )
        conn.execute(
            "INSERT INTO solve_job (id, tenant_id, ward_id, period_id, input_id, status, "
            "base_roster_version, requested_by) VALUES (%s, %s, %s, %s, %s, %s, 0, %s)",
            (job, db.tenant, db.ward, period, solve_input, status, db.user),
        )
    return job


@pytest.mark.parametrize("status", ["queued", "running", "succeeded"])
def test_queued_or_running_jobs_block_without_being_touched(
    upgrade_database: UpgradeDatabase, tmp_path: Path, status: str
) -> None:
    db = upgrade_database
    job = _seed_job(db, status)
    with psycopg.connect(db.dsn) as conn:
        before = conn.execute("SELECT row_to_json(j) FROM solve_job j").fetchall()
    path = tmp_path / "jobs.json"
    result = preflight(db, "before-upgrade", path)
    report = json.loads(path.read_text(encoding="utf-8"))
    active = status in ("queued", "running")
    assert result.returncode == (2 if active else 0), result.stdout
    assert report["active_jobs"] == (1 if active else 0)
    assert ("PREFLIGHT_JOBS_ACTIVE" in report["blockers"]) is active
    assert report["can_upgrade"] is not active
    with psycopg.connect(db.dsn) as conn:
        assert conn.execute("SELECT row_to_json(j) FROM solve_job j").fetchall() == before
        assert conn.execute("SELECT status FROM solve_job WHERE id = %s", (job,)).fetchone() == (
            status,
        )


def _resume(db: UpgradeDatabase, tmp_path: Path, keys: dict[str, bytes], name: str):
    path = tmp_path / f"{name}.json"
    result = preflight(db, "before-resume", path, env=isolated_env(db, keys=keys))
    text = path.read_text(encoding="utf-8")
    return result, json.loads(text), text


def test_legacy_records_need_maintenance_and_unclassified_copies_stay_blocked(
    upgrade_database: UpgradeDatabase, tmp_path: Path
) -> None:
    db = upgrade_database
    marker = "private-idempotency-key-marker"
    with psycopg.connect(db.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO rule_set_version (tenant_id, ward_id, version, rules, note, created_by) "
            "VALUES (%s, %s, 1, '[]', '合成备注：旧版本', %s)",
            (db.tenant, db.ward, db.user),
        )
        conn.execute(
            "INSERT INTO idempotency_record (tenant_id, user_id, key, request_hash, "
            "status_code, body) VALUES (%s, %s, %s, 'h', 200, '{}')",
            (db.tenant, db.user, marker),
        )
    migrate.upgrade(db.url, "0033")
    with psycopg.connect(db.dsn) as conn:
        before = conn.execute("SELECT row_to_json(r) FROM rule_set_version r").fetchall()
    result, report, text = _resume(db, tmp_path, {"current": os.urandom(32)}, "legacy")
    assert result.returncode == 2
    assert {"PRIVACY_MAINTENANCE_REQUIRED", "PRIVACY_REVIEW_REQUIRED"} <= set(report["blockers"])
    assert report["counts"]["convertible"] >= 1 and report["counts"]["blocked"] >= 1
    assert report["can_resume"] is False
    assert marker not in text and marker not in result.stdout
    with psycopg.connect(db.dsn) as conn:
        assert conn.execute("SELECT row_to_json(r) FROM rule_set_version r").fetchall() == before
        assert conn.execute("SELECT count(*) FROM idempotency_record").fetchone() == (1,)


def _seed_session(db: UpgradeDatabase, privacy_version: int = 1) -> uuid.UUID:
    session = uuid.uuid4()
    with psycopg.connect(db.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO ai_session (id, tenant_id, ward_id, user_id, dsh_session_id, "
            "privacy_version) VALUES (%s, %s, %s, %s, %s, %s)",
            (session, db.tenant, db.ward, db.user, f"synthetic-{session.hex}", privacy_version),
        )
    return session


def _seed_preview(
    db: UpgradeDatabase,
    cipher: PrivacyCipher,
    session: uuid.UUID,
    *,
    dispatched: bool = False,
    tamper: bool = False,
) -> uuid.UUID:
    row = {
        "id": uuid.uuid4(),
        "tenant_id": db.tenant,
        "ward_id": db.ward,
        "user_id": db.user,
        "ai_session_id": session,
    }
    payload = cipher.seal_json(
        {"model_text": "S001 下周三休息", "private_note": None}, stored_context(row)
    )
    if tamper:
        raw = bytearray(base64.b64decode(payload["ciphertext"]))
        raw[0] ^= 1
        payload["ciphertext"] = base64.b64encode(bytes(raw)).decode("ascii")
    dispatch = (
        cipher.seal_json(
            {"model_text": "S001 下周三休息", "context": "合成上下文"},
            stored_context(row, "dispatch_payload"),
        )
        if dispatched
        else None
    )
    with psycopg.connect(db.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO ai_message_preview (id, tenant_id, ward_id, user_id, ai_session_id, "
            "payload, expires_at, send_started_at, dispatch_payload) VALUES "
            "(%s, %s, %s, %s, %s, %s, now() + interval '10 minutes', %s, %s)",
            (
                row["id"],
                db.tenant,
                db.ward,
                db.user,
                session,
                Jsonb(payload),
                datetime.now(UTC) if dispatched else None,
                Jsonb(dispatch) if dispatch is not None else None,
            ),
        )
    return row["id"]


@pytest.mark.parametrize("keep_old_key", [True, False])
def test_preview_and_dispatch_envelopes_need_every_key_they_were_sealed_with(
    upgrade_database: UpgradeDatabase, tmp_path: Path, keep_old_key: bool
) -> None:
    db = upgrade_database
    migrate.upgrade(db.url, "0033")
    old, current = os.urandom(32), os.urandom(32)
    sealed_old = PrivacyCipher(active_key_id="old", keys={"old": old})
    sealed_current = PrivacyCipher(active_key_id="current", keys={"current": current})
    session = _seed_session(db)
    _seed_preview(db, sealed_old, session)
    confirmed = _seed_preview(db, sealed_current, session, dispatched=True)
    with psycopg.connect(db.dsn, autocommit=True) as conn:
        conn.execute(
            "UPDATE ai_message_preview SET confirmed_at = now() WHERE id = %s", (confirmed,)
        )
    keys = {"current": current} | ({"old": old} if keep_old_key else {})
    result, report, _ = _resume(db, tmp_path, keys, "keys")
    assert report["previews"] == {"checked": 2, "unreadable": 0 if keep_old_key else 1}
    assert result.returncode == (0 if keep_old_key else 2), result.stdout
    assert report["can_resume"] is keep_old_key
    assert ("PRIVACY_DATA_UNAVAILABLE" in report["blockers"]) is not keep_old_key


def test_a_tampered_preview_blocks_resume(
    upgrade_database: UpgradeDatabase, tmp_path: Path
) -> None:
    db = upgrade_database
    migrate.upgrade(db.url, "0033")
    key = os.urandom(32)
    _seed_preview(
        db, PrivacyCipher(active_key_id="k", keys={"k": key}), _seed_session(db), tamper=True
    )
    result, report, _ = _resume(db, tmp_path, {"k": key}, "tamper")
    assert result.returncode == 2
    assert report["previews"] == {"checked": 1, "unreadable": 1}
    assert "PRIVACY_DATA_UNAVAILABLE" in report["blockers"]


def test_an_unconfirmed_dispatch_requires_recovery_and_legacy_sessions_are_only_counted(
    upgrade_database: UpgradeDatabase, tmp_path: Path
) -> None:
    db = upgrade_database
    migrate.upgrade(db.url, "0033")
    key = os.urandom(32)
    preview = _seed_preview(
        db, PrivacyCipher(active_key_id="k", keys={"k": key}), _seed_session(db), dispatched=True
    )
    _seed_session(db, privacy_version=0)
    with psycopg.connect(db.dsn) as conn:
        before = conn.execute("SELECT row_to_json(p) FROM ai_message_preview p").fetchall()
    result, report, _ = _resume(db, tmp_path, {"k": key}, "dispatch")
    assert result.returncode == 2
    assert report["dispatch_pending"] == 1
    assert report["legacy_sessions"] == 1
    assert "PREFLIGHT_SEND_RECOVERY_REQUIRED" in report["blockers"]
    assert report["can_resume"] is False
    with psycopg.connect(db.dsn) as conn:
        assert conn.execute("SELECT row_to_json(p) FROM ai_message_preview p").fetchall() == before
        assert conn.execute(
            "SELECT privacy_version FROM ai_session WHERE privacy_version = 0"
        ).fetchall() == [(0,)]
    assert preview


@pytest.mark.parametrize("keep_old_key", [True, False])
def test_rule_envelopes_sealed_with_a_historical_key_need_that_key(
    upgrade_database: UpgradeDatabase, tmp_path: Path, keep_old_key: bool
) -> None:
    db = upgrade_database
    migrate.upgrade(db.url, "0033")
    old, current = os.urandom(32), os.urandom(32)
    with connect_dicts(
        db.dsn, privacy=PrivacyCipher(active_key_id="old", keys={"old": old})
    ) as conn:
        rules, note, private = pack_version(conn, db.tenant, db.ward, 1, [], "合成私密备注")
        conn.execute(
            "INSERT INTO rule_set_version (tenant_id, ward_id, version, rules, note, created_by, "
            "private_fields) VALUES (%s, %s, 1, %s, %s, %s, %s)",
            (db.tenant, db.ward, Jsonb(rules), note, db.user, Jsonb(private)),
        )
    keys = {"current": current} | ({"old": old} if keep_old_key else {})
    result, report, _ = _resume(db, tmp_path, keys, "rule-keys")
    assert result.returncode == (0 if keep_old_key else 2), result.stdout
    assert report["counts"]["verified"] == 1 if keep_old_key else report["counts"]["blocked"] == 1
    assert report["can_resume"] is keep_old_key


@pytest.mark.parametrize("revision", ["0008", "0010"])
def test_each_known_older_schema_can_upgrade_but_never_resume(
    upgrade_database: UpgradeDatabase, tmp_path: Path, revision: str
) -> None:
    db = upgrade_database
    migrate.upgrade(db.url, revision)
    path = tmp_path / "older.json"
    result = preflight(db, "before-upgrade", path)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert result.returncode == 0, result.stdout
    assert report["revision"] == revision
    assert report["can_upgrade"] is True and report["can_resume"] is False


def test_an_unknown_schema_is_blocked_without_echoing_it(
    upgrade_database: UpgradeDatabase, tmp_path: Path
) -> None:
    db = upgrade_database
    marker = "zz_private_revision_marker"
    with psycopg.connect(db.dsn, autocommit=True) as conn:
        conn.execute("UPDATE alembic_version SET version_num = %s", (marker,))
    for phase in ("before-upgrade", "before-resume"):
        path = tmp_path / f"{phase}.json"
        result = preflight(db, phase, path)
        text = path.read_text(encoding="utf-8")
        report = json.loads(text)
        assert result.returncode == 2
        assert report["revision"] == "unrecognized"
        assert "PREFLIGHT_SCHEMA_UNSUPPORTED" in report["blockers"]
        assert report["can_upgrade"] is False and report["can_resume"] is False
        assert marker not in text and marker not in result.stdout + result.stderr


def test_before_upgrade_reports_structure_ready_without_resuming_or_writing(
    upgrade_database: UpgradeDatabase, tmp_path
) -> None:
    db = upgrade_database
    with psycopg.connect(db.dsn) as conn:
        before = conn.execute("SELECT row_to_json(w) FROM ward w ORDER BY id").fetchall()
    path = tmp_path / "before.json"
    result = preflight(db, "before-upgrade", path)
    assert result.returncode == 0, (result.stdout, result.stderr)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["schema"] == "nsched-upgrade-preflight/v1"
    assert report["status"] == "ready"
    assert report["revision"] == "0007"
    assert report["can_upgrade"] is True and report["can_resume"] is False
    assert report["privacy_checked"] is False
    assert report["all_copies_clean"] is False
    with psycopg.connect(db.dsn) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0007",)
        assert conn.execute("SELECT row_to_json(w) FROM ward w ORDER BY id").fetchall() == before
        assert conn.execute("SELECT count(*) FROM audit_event").fetchone() == (0,)


@pytest.mark.parametrize(
    "revision",
    [
        "0007",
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
        "0028",
        "0029",
        "0030",
        "0031",
        "0032",
        "0033",
    ],
)
def test_resume_requires_the_current_schema_and_verified_storage(
    upgrade_database: UpgradeDatabase, tmp_path, revision: str
) -> None:
    db = upgrade_database
    migrate.upgrade(db.url, revision)
    path = tmp_path / "resume.json"
    result = preflight(db, "before-resume", path)
    assert path.exists(), (result.stdout, result.stderr)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert result.returncode == (0 if revision == "0033" else 2)
    assert report["can_resume"] is (revision == "0033")
    assert report["can_upgrade"] is False
    assert report["privacy_checked"] is (revision == "0033")
    if revision != "0033":
        assert "PREFLIGHT_SCHEMA_UPGRADE_REQUIRED" in report["blockers"]
    with psycopg.connect(db.dsn) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (revision,)


def test_active_joint_solve_job_blocks_preflight_at_0017(
    upgrade_database: UpgradeDatabase, tmp_path: Path
) -> None:
    db = upgrade_database
    migrate.upgrade(db.url, "0033")
    dept_id, job_id = uuid.uuid4(), uuid.uuid4()
    with psycopg.connect(db.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO department (id, tenant_id, code, name) "
            "VALUES (%s, %s, 'D_PF', '预检大科')",
            (dept_id, db.tenant),
        )
        conn.execute(
            "INSERT INTO joint_solve_job "
            "(id, tenant_id, department_id, start_date, end_date, status, fingerprint, problem, "
            "requested_by) VALUES (%s, %s, %s, '2026-12-07', '2026-12-13', 'running', 'fp', "
            "'{}', %s)",
            (job_id, db.tenant, dept_id, db.user),
        )
    path = tmp_path / "joint-active.json"
    result = preflight(db, "before-resume", path)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert result.returncode == 2
    assert report["active_jobs"] == 1
    assert "PREFLIGHT_JOBS_ACTIVE" in report["blockers"]


@pytest.mark.parametrize("role", [OWNER_ROLE, APP_ROLE])
def test_idle_clients_block_upgrade_instead_of_treating_an_acknowledgement_as_stop_proof(
    upgrade_database: UpgradeDatabase, tmp_path, role: str
) -> None:
    db = upgrade_database
    with psycopg.connect(db.cluster.dsn(role, db.name), autocommit=True) as idle:
        idle.execute("SELECT 1")
        path = tmp_path / "busy.json"
        result = preflight(db, "before-upgrade", path)
        report = json.loads(path.read_text(encoding="utf-8"))
        assert result.returncode == 2
        assert report["can_upgrade"] is False and report["can_resume"] is False
        assert "PREFLIGHT_CONNECTIONS_ACTIVE" in report["blockers"]
        assert report["other_clients"] >= 1
        assert idle.execute("SELECT 1").fetchone() == (1,)
