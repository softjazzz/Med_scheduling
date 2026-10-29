"""Explicit maintenance CLI: only isolated synthetic database fixtures."""

from __future__ import annotations

import base64
import json
import os
import uuid
from pathlib import Path

import pytest
from conftest import DBNAME
from psycopg.types.json import Jsonb

from nsched_api.pgcluster import OWNER_ROLE

PRIVATE = "synthetic-private-maintenance-marker"


@pytest.fixture(autouse=True)
def private_key(monkeypatch):
    key = os.urandom(32)
    monkeypatch.setenv("NSCHED_PRIVACY_ACTIVE_KEY_ID", "maintenance-test")
    monkeypatch.setenv(
        "NSCHED_PRIVACY_KEYS_JSON",
        json.dumps({"maintenance-test": base64.b64encode(key).decode("ascii")}),
    )
    return key


def test_dry_run_is_read_only_and_never_reports_private_text(
    cluster, owner, world, monkeypatch, capsys, tmp_path
):
    from nsched_api import privacy_maintenance

    entry = {
        "rule": {
            "id": "r-private",
            "template": "T03",
            "business_label": PRIVATE,
            "params": {"staff": {"ids": ["S001"]}, "shifts": {"codes": ["N"]}},
        },
        "meta": {"reason_sensitive": True, "reason": PRIVATE, "quote": PRIVATE},
    }
    owner.execute(
        "INSERT INTO rule_set_version "
        "(tenant_id, ward_id, version, rules, note, created_by) VALUES (%s,%s,1,%s,%s,%s)",
        (world.tenant, world.ward, Jsonb([entry]), PRIVATE, world.head_nurse),
    )
    monkeypatch.setenv("NSCHED_OWNER_DSN", cluster.dsn(OWNER_ROLE, DBNAME))
    report = tmp_path / "review.json"
    result = privacy_maintenance.main(
        [
            "dry-run",
            "--tenant",
            str(world.tenant),
            "--ward",
            str(world.ward),
            "--report",
            str(report),
        ]
    )
    manifest = json.loads(report.read_text(encoding="utf-8"))
    assert result == 0
    assert manifest["counts"]["convertible"] == 1
    assert manifest["counts"]["blocked"] == 0
    assert manifest["all_copies_clean"] is False
    assert PRIVATE not in report.read_text(encoding="utf-8") + capsys.readouterr().out
    stored = owner.execute(
        "SELECT rules, note FROM rule_set_version WHERE ward_id = %s", (world.ward,)
    ).fetchone()
    assert stored == ([entry], PRIVATE)


@pytest.mark.parametrize(
    "dsn",
    [
        "host=127.0.0.1 port=5432 dbname=synthetic user=nsched_owner",
        "host=127.0.0.1 dbname=synthetic user=nsched_owner",
        "host=127.0.0.1 port=6543 dbname=synthetic user=nsched_app",
        "host=127.0.0.1 port=6543 user=nsched_owner",
    ],
)
def test_unsafe_connections_are_rejected_before_any_connection(dsn, monkeypatch, capsys, tmp_path):
    from nsched_api import privacy_maintenance
    from nsched_api.db import Conn

    def never_connect(*_args, **_kwargs):
        pytest.fail("maintenance attempted an unsafe database connection")

    monkeypatch.setattr(Conn, "connect", never_connect)
    monkeypatch.setenv("NSCHED_OWNER_DSN", dsn)
    result = privacy_maintenance.main(
        [
            "dry-run",
            "--tenant",
            "00000000-0000-0000-0000-000000000001",
            "--ward",
            "00000000-0000-0000-0000-000000000002",
            "--report",
            str(tmp_path / "never-created.json"),
        ]
    )
    output = capsys.readouterr().out
    assert result == 2
    assert "MAINTENANCE_TARGET_REJECTED" in output
    assert dsn not in output
    assert not (tmp_path / "never-created.json").exists()


def _legacy_copy(owner, world, kind):
    identity = uuid.uuid4()
    if kind == "title":
        owner.execute(
            "INSERT INTO ai_session (id, tenant_id, ward_id, user_id, dsh_session_id, title) "
            "VALUES (%s,%s,%s,%s,%s,%s)",
            (identity, world.tenant, world.ward, world.head_nurse, str(identity), PRIVATE),
        )
    elif kind == "unattributed_replay":
        owner.execute(
            "INSERT INTO idempotency_record "
            "(tenant_id,user_id,key,request_hash,status_code,body) VALUES (%s,%s,%s,%s,200,%s)",
            (world.tenant, world.head_nurse, PRIVATE, "0" * 64, Jsonb({"reason": PRIVATE})),
        )
    elif kind == "audit_reason":
        owner.execute(
            "INSERT INTO audit_event "
            "(id,tenant_id,ward_id,action,target_type,detail,trace_id) "
            "VALUES (%s,%s,%s,'roster.unlock','roster',%s,'synthetic')",
            (identity, world.tenant, world.ward, Jsonb({"reason": PRIVATE})),
        )
    elif kind == "unmarked_rule":
        owner.execute(
            "INSERT INTO rule_set_version "
            "(tenant_id,ward_id,version,rules,created_by) VALUES (%s,%s,1,%s,%s)",
            (
                world.tenant,
                world.ward,
                Jsonb([{"rule": {"business_label": PRIVATE}, "meta": {"reason": PRIVATE}}]),
                world.head_nurse,
            ),
        )
    elif kind == "event_error":
        proposal = _supported_records(owner, world)
        session = owner.execute(
            "SELECT ai_session_id FROM proposal WHERE id = %s", (proposal,)
        ).fetchone()[0]
        owner.execute(
            "INSERT INTO ai_event "
            "(id,tenant_id,ai_session_id,proposal_id,status,request_id,last_error) "
            "VALUES (%s,%s,%s,%s,'accepted_modified',%s,%s)",
            (identity, world.tenant, session, proposal, str(identity), PRIVATE),
        )
    else:
        period, input_id = uuid.uuid4(), uuid.uuid4()
        owner.execute(
            "INSERT INTO schedule_period (id,tenant_id,ward_id,start_date,end_date) "
            "VALUES (%s,%s,%s,'2026-01-01','2026-01-31')",
            (period, world.tenant, world.ward),
        )
        if kind == "publication_note":
            owner.execute(
                "INSERT INTO roster_publication "
                "(id,tenant_id,ward_id,period_id,version,kind,note,published_by) "
                "VALUES (%s,%s,%s,%s,1,'publish',%s,%s)",
                (identity, world.tenant, world.ward, period, PRIVATE, world.head_nurse),
            )
        elif kind == "roster_note":
            owner.execute(
                "INSERT INTO roster_version "
                "(id,tenant_id,ward_id,period_id,version,source,cells,rule_set_version,"
                "config_version,requests_version,hard_violations,publishable,note) "
                "VALUES (%s,%s,%s,%s,1,'manual','{}',0,0,0,0,true,%s)",
                (identity, world.tenant, world.ward, period, PRIVATE),
            )
        else:
            owner.execute(
                "INSERT INTO solve_input "
                "(id,tenant_id,ward_id,period_id,fingerprint,problem,rule_set_version,"
                "config_version,requests_version) VALUES (%s,%s,%s,%s,%s,%s,0,0,0)",
                (
                    input_id,
                    world.tenant,
                    world.ward,
                    period,
                    "sha256:original-fingerprint",
                    Jsonb({"rules": [{"business_label": PRIVATE}]}),
                ),
            )
            if kind == "diagnosis":
                job = uuid.uuid4()
                owner.execute(
                    "INSERT INTO solve_job "
                    "(id,tenant_id,ward_id,period_id,input_id,base_roster_version,requested_by) "
                    "VALUES (%s,%s,%s,%s,%s,0,%s)",
                    (job, world.tenant, world.ward, period, input_id, world.head_nurse),
                )
                owner.execute(
                    "INSERT INTO solve_result "
                    "(id,tenant_id,ward_id,job_id,status,publishable,message,diagnosis) "
                    "VALUES (%s,%s,%s,%s,'infeasible',false,'synthetic',%s)",
                    (identity, world.tenant, world.ward, job, Jsonb({"labels": [PRIVATE]})),
                )


@pytest.mark.parametrize(
    "kind",
    [
        "input",
        "diagnosis",
        "unattributed_replay",
        "title",
        "unmarked_rule",
        "roster_note",
        "publication_note",
        "audit_reason",
        "event_error",
    ],
)
def test_unsupported_legacy_copies_block_and_are_not_exposed_or_changed(
    kind, cluster, owner, world, monkeypatch, capsys, tmp_path
):
    from nsched_api import privacy_maintenance

    _legacy_copy(owner, world, kind)
    monkeypatch.setenv("NSCHED_OWNER_DSN", cluster.dsn(OWNER_ROLE, DBNAME))
    path = tmp_path / "blocked.json"
    result = privacy_maintenance.main(
        ["dry-run", "--tenant", str(world.tenant), "--ward", str(world.ward), "--report", str(path)]
    )
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert result == 2
    assert manifest["counts"]["blocked"] >= 1
    assert any(row["status"] == "review_required" for row in manifest["records"])
    assert PRIVATE not in path.read_text(encoding="utf-8") + capsys.readouterr().out
    if kind in {"input", "diagnosis"}:
        stored = owner.execute("SELECT fingerprint, problem FROM solve_input").fetchone()
        assert stored == ("sha256:original-fingerprint", {"rules": [{"business_label": PRIVATE}]})


def _supported_records(owner, world):
    entry = {
        "rule": {
            "id": "r-private",
            "template": "T03",
            "business_label": PRIVATE,
            "params": {"staff": {"ids": ["S001"]}, "shifts": {"codes": ["N"]}},
        },
        "meta": {
            "reason_sensitive": True,
            "reason": PRIVATE,
            "quote": PRIVATE,
            "confirmed_by": str(world.head_nurse),
            "confirmed_at": "2026-01-01T00:00:00Z",
        },
    }
    owner.execute(
        "INSERT INTO rule_set_version "
        "(tenant_id,ward_id,version,rules,note,created_by) VALUES (%s,%s,1,%s,%s,%s)",
        (world.tenant, world.ward, Jsonb([entry]), PRIVATE, world.head_nurse),
    )
    session, proposal = uuid.uuid4(), uuid.uuid4()
    owner.execute(
        "INSERT INTO ai_session (id,tenant_id,ward_id,user_id,dsh_session_id) "
        "VALUES (%s,%s,%s,%s,%s)",
        (session, world.tenant, world.ward, world.head_nurse, str(session)),
    )
    owner.execute(
        "INSERT INTO proposal "
        "(id,tenant_id,ward_id,ai_session_id,kind,target_rule_id,origin,quote,draft,base_entry,"
        "base_version,preview,status,decision_reason,decided_by,decided_at,result_version,"
        "expires_at,private_version,resolved_entry,resolved_preview) "
        "VALUES (%s,%s,%s,%s,'rule.update','r-private','interview',%s,%s,%s,1,%s,"
        "'accepted_modified',%s,%s,'2026-01-01',1,'2026-01-08',3,%s,%s)",
        (
            proposal,
            world.tenant,
            world.ward,
            session,
            PRIVATE,
            Jsonb(entry),
            Jsonb(entry),
            Jsonb({"readback": PRIVATE}),
            PRIVATE,
            world.head_nurse,
            Jsonb(entry),
            Jsonb({"readback": PRIVATE}),
        ),
    )
    return proposal


def test_apply_preserves_rule_and_proposal_history_and_repeat_does_not_reencrypt(
    cluster, owner, world, monkeypatch, capsys, tmp_path, private_key
):
    from nsched_api import privacy_maintenance
    from nsched_api.db import connect_dicts
    from nsched_api.domain.proposals import hydrate_private
    from nsched_api.domain.rule_privacy import hydrate_version
    from nsched_api.privacy_crypto import PrivacyCipher

    proposal = _supported_records(owner, world)
    dsn = cluster.dsn(OWNER_ROLE, DBNAME)
    monkeypatch.setenv("NSCHED_OWNER_DSN", dsn)
    cipher = PrivacyCipher(active_key_id="maintenance-test", keys={"maintenance-test": private_key})
    with connect_dicts(dsn, privacy=cipher) as conn:
        old_rule = conn.execute("SELECT * FROM rule_set_version").fetchone()
        old_proposal = conn.execute("SELECT * FROM proposal WHERE id = %s", (proposal,)).fetchone()
    assert old_rule is not None and old_proposal is not None
    scope = ["--tenant", str(world.tenant), "--ward", str(world.ward)]
    manifest = tmp_path / "approved.json"
    assert privacy_maintenance.main(["dry-run", *scope, "--report", str(manifest)]) == 0
    assert (
        privacy_maintenance.main(
            ["apply", *scope, "--manifest", str(manifest), "--confirm-maintenance"]
        )
        == 0
    )
    with connect_dicts(dsn, privacy=cipher) as conn:
        rule = conn.execute("SELECT * FROM rule_set_version").fetchone()
        prop = conn.execute("SELECT * FROM proposal WHERE id = %s", (proposal,)).fetchone()
        assert rule is not None and prop is not None
        restored_rule = hydrate_version(conn, rule, private=True)
        restored_proposal = hydrate_private(conn, prop)
    assert restored_rule | {"private_fields": None} == old_rule
    assert restored_proposal | {"private_fields": None} == old_proposal
    assert PRIVATE not in json.dumps([rule, prop], default=str)
    assert owner.execute("SELECT count(*) FROM ai_event").fetchone() == (0,)
    assert owner.execute("SELECT count(*) FROM audit_event").fetchone() == (0,)
    again = tmp_path / "verified.json"
    assert privacy_maintenance.main(["dry-run", *scope, "--report", str(again)]) == 0
    assert json.loads(again.read_text(encoding="utf-8"))["counts"]["verified"] == 2
    assert (
        privacy_maintenance.main(
            ["apply", *scope, "--manifest", str(again), "--confirm-maintenance"]
        )
        == 0
    )
    after = owner.execute("SELECT private_fields FROM rule_set_version").fetchone()
    assert after == (rule["private_fields"],)
    assert owner.execute("SELECT private_fields FROM proposal").fetchone() == (
        prop["private_fields"],
    )
    assert PRIVATE not in capsys.readouterr().out


@pytest.mark.parametrize("error", [None, "AI_UNAVAILABLE", "AI_SESSION_PRIVACY_UPGRADE_REQUIRED"])
def test_fixed_ai_event_codes_do_not_block_supported_conversion(
    error, cluster, owner, world, monkeypatch, tmp_path
):
    from nsched_api import privacy_maintenance

    _legacy_copy(owner, world, "event_error")
    owner.execute("UPDATE ai_event SET last_error = %s", (error,))
    monkeypatch.setenv("NSCHED_OWNER_DSN", cluster.dsn(OWNER_ROLE, DBNAME))
    report = tmp_path / "codes.json"
    assert (
        privacy_maintenance.main(
            [
                "dry-run",
                "--tenant",
                str(world.tenant),
                "--ward",
                str(world.ward),
                "--report",
                str(report),
            ]
        )
        == 0
    )
    manifest = json.loads(report.read_text(encoding="utf-8"))
    assert manifest["counts"]["blocked"] == 0
    assert manifest["counts"]["convertible"] == 2
    assert owner.execute("SELECT last_error FROM ai_event").fetchone() == (error,)


@pytest.mark.parametrize("field", ["description", "confirmed_by_name"])
def test_unclassified_legacy_rule_decorations_block_without_erasing(
    field, cluster, owner, world, monkeypatch, capsys, tmp_path
):
    from nsched_api import privacy_maintenance

    _supported_records(owner, world)
    rules = owner.execute("SELECT rules FROM rule_set_version").fetchone()[0]
    rules[0][field] = PRIVATE
    owner.execute("UPDATE rule_set_version SET rules = %s", (Jsonb(rules),))
    monkeypatch.setenv("NSCHED_OWNER_DSN", cluster.dsn(OWNER_ROLE, DBNAME))
    path = tmp_path / "decorations.json"
    assert (
        privacy_maintenance.main(
            [
                "dry-run",
                "--tenant",
                str(world.tenant),
                "--ward",
                str(world.ward),
                "--report",
                str(path),
            ]
        )
        == 2
    )
    assert PRIVATE not in path.read_text(encoding="utf-8") + capsys.readouterr().out
    assert owner.execute("SELECT rules FROM rule_set_version").fetchone() == (rules,)


@pytest.mark.parametrize("dependency", ["privacy.py", "rule_text.py"])
def test_changed_projection_implementation_invalidates_approved_manifest(
    dependency, cluster, owner, world, monkeypatch, capsys, tmp_path
):
    from nsched_api import privacy_maintenance

    _supported_records(owner, world)
    monkeypatch.setenv("NSCHED_OWNER_DSN", cluster.dsn(OWNER_ROLE, DBNAME))
    scope = ["--tenant", str(world.tenant), "--ward", str(world.ward)]
    path = tmp_path / "implementation.json"
    assert privacy_maintenance.main(["dry-run", *scope, "--report", str(path)]) == 0
    before = owner.execute("SELECT * FROM rule_set_version").fetchall()
    read_bytes = Path.read_bytes

    def changed_file_read(source):
        content = read_bytes(source)
        if source.name == dependency and source.parent.name == "domain":
            return content + b"\n# synthetic deployment implementation change\n"
        return content

    # Simulate a deployment's file-system boundary, never edit repository code in a test.
    monkeypatch.setattr(Path, "read_bytes", changed_file_read)
    assert (
        privacy_maintenance.main(
            ["apply", *scope, "--manifest", str(path), "--confirm-maintenance"]
        )
        == 2
    )
    assert "MAINTENANCE_MANIFEST_STALE" in capsys.readouterr().out
    assert owner.execute("SELECT * FROM rule_set_version").fetchall() == before


@pytest.mark.parametrize(
    "arguments",
    [
        [PRIVATE],
        [
            "dry-run",
            "--tenant",
            "00000000-0000-0000-0000-000000000001",
            "--ward",
            "00000000-0000-0000-0000-000000000002",
            "--unknown",
            PRIVATE,
        ],
    ],
)
def test_invalid_cli_arguments_never_echo_original_text(arguments, monkeypatch, capsys):
    from nsched_api import privacy_maintenance
    from nsched_api.db import Conn

    def never_connect(*_args, **_kwargs):
        pytest.fail("invalid arguments attempted a database connection")

    monkeypatch.setattr(Conn, "connect", never_connect)
    assert privacy_maintenance.main(arguments) == 2
    output = capsys.readouterr()
    assert PRIVATE not in output.out + output.err
    assert "MAINTENANCE_ARGUMENTS_REQUIRED" in output.out


def test_apply_rolls_back_all_rows_when_second_conversion_fails(
    cluster, owner, world, monkeypatch, capsys, tmp_path
):
    """Protection regression: real database failure after the first UPDATE is atomic."""
    from nsched_api import privacy_maintenance

    _supported_records(owner, world)
    monkeypatch.setenv("NSCHED_OWNER_DSN", cluster.dsn(OWNER_ROLE, DBNAME))
    before_rules = owner.execute("SELECT * FROM rule_set_version").fetchall()
    before_proposals = owner.execute("SELECT * FROM proposal").fetchall()
    scope = ["--tenant", str(world.tenant), "--ward", str(world.ward)]
    manifest = tmp_path / "rollback.json"
    assert privacy_maintenance.main(["dry-run", *scope, "--report", str(manifest)]) == 0
    # Sequences are not rolled back: this witnesses the first row was converted
    # inside the failed transaction, not merely rejected before any write.
    owner.execute("CREATE SEQUENCE maintenance_failure_seen")
    owner.execute(
        "CREATE FUNCTION maintenance_fail_proposal() RETURNS trigger LANGUAGE plpgsql AS $$ "
        "BEGIN IF EXISTS (SELECT 1 FROM rule_set_version WHERE private_fields IS NOT NULL) "
        "THEN PERFORM nextval('maintenance_failure_seen'); END IF; "
        "RAISE EXCEPTION 'synthetic-private-maintenance-marker'; END $$"
    )
    owner.execute(
        "CREATE TRIGGER maintenance_failure BEFORE UPDATE ON proposal "
        "FOR EACH ROW EXECUTE FUNCTION maintenance_fail_proposal()"
    )
    try:
        assert (
            privacy_maintenance.main(
                ["apply", *scope, "--manifest", str(manifest), "--confirm-maintenance"]
            )
            == 2
        )
        output = capsys.readouterr()
        assert "MAINTENANCE_FAILED" in output.out
        assert PRIVATE not in output.out + output.err
        assert owner.execute("SELECT is_called FROM maintenance_failure_seen").fetchone() == (True,)
        assert owner.execute("SELECT * FROM rule_set_version").fetchall() == before_rules
        assert owner.execute("SELECT * FROM proposal").fetchall() == before_proposals
        assert owner.execute("SELECT count(*) FROM audit_event").fetchone() == (0,)
        assert owner.execute("SELECT count(*) FROM ai_event").fetchone() == (0,)
    finally:
        owner.execute("DROP TRIGGER maintenance_failure ON proposal")
        owner.execute("DROP FUNCTION maintenance_fail_proposal()")
        owner.execute("DROP SEQUENCE maintenance_failure_seen")
