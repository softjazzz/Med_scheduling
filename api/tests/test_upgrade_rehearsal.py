"""S23: the synthetic upgrade/recovery rehearsal, run through its public CLI only."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

TOOL = Path(__file__).resolve().parents[2] / "tools" / "dev" / "upgrade_rehearsal.py"
# Host configuration that must never become a rehearsal target (documentation-only addresses).
SENTINELS = {
    "NSCHED_OWNER_DSN": "host=203.0.113.9 port=5432 user=nsched_owner dbname=real_instance",
    "NSCHED_DATABASE_DSN": "host=203.0.113.9 port=5432 user=nsched_app dbname=real_instance",
    "NSCHED_BRIDGE_URL": "http://203.0.113.9/real-bridge",
    "NSCHED_PRIVACY_ACTIVE_KEY_ID": "real-key-id",
    "NSCHED_PRIVACY_KEYS_JSON": "{}",
    "PGHOST": "203.0.113.9",
    "PGPORT": "5432",
    "PGDATABASE": "real_instance",
}


def _run(report: Path, extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NSCHED_", "PG"))}
    env.update(extra or {})
    return subprocess.run(
        [sys.executable, str(TOOL), "--report", str(report)],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=900,
    )


@pytest.fixture(scope="module")
def rehearsal(tmp_path_factory: pytest.TempPathFactory) -> tuple[Any, dict[str, Any], str]:
    report = tmp_path_factory.mktemp("rehearsal") / "report.json"
    result = _run(report, SENTINELS)
    assert report.exists(), (result.stdout, result.stderr[-3000:])
    text = report.read_text(encoding="utf-8")
    return result, json.loads(text), text


def _checks(report: dict[str, Any]) -> dict[str, str]:
    return {c["name"]: c["status"] for c in report["checks"]}


def test_an_existing_report_is_never_overwritten(tmp_path: Path) -> None:
    report = tmp_path / "report.json"
    report.write_text("earlier evidence\n", encoding="utf-8")
    result = _run(report)
    assert result.returncode == 2
    assert json.loads(result.stdout) == {"status": "rejected", "code": "REHEARSAL_REPORT_EXISTS"}
    assert report.read_text(encoding="utf-8") == "earlier evidence\n"


def test_the_rehearsal_only_uses_its_own_temporary_instance(rehearsal) -> None:
    result, report, text = rehearsal
    assert result.returncode == 0, (result.stdout, result.stderr[-3000:])
    assert report["schema"] == "nsched-upgrade-rehearsal/v1"
    assert report["status"] == "passed"
    assert report["production_ready"] is False and report["all_copies_clean"] is False
    assert report["instance"]["port"] != 5432
    assert report["cleanup"] == "removed"
    assert not Path(report["instance"]["root"]).exists()
    for value in SENTINELS.values():
        if len(value) > 4:
            assert value not in text and value not in result.stdout
    assert "ciphertext" not in text


def test_legacy_storage_is_upgraded_then_maintained_before_authorized_reads(rehearsal) -> None:
    _, report, _ = rehearsal
    checks = _checks(report)
    for name in (
        "legacy_seeded_0007",
        "upgraded_to_0033",
        "reads_blocked_before_maintenance",
        "preflight_requires_maintenance",
        "maintenance_applied",
        "authorized_reads_after_maintenance",
        "reader_sees_no_private_text",
        "business_identity_unchanged",
        "legacy_session_send_refused",
        "preflight_ready_after_maintenance",
        "downgrade_0033_to_0032_lossless",
        "downgrade_0032_to_0031_lossless",
        "downgrade_0031_to_0030_lossless",
        "downgrade_0030_to_0029_lossless",
        "downgrade_0029_to_0028_lossless",
        "downgrade_0028_to_0027_lossless",
        "downgrade_0027_to_0026_lossless",
        "downgrade_0026_to_0025_lossless",
        "downgrade_0025_to_0024_lossless",
        "downgrade_0024_to_0023_lossless",
        "downgrade_0023_to_0022_lossless",
        "downgrade_0015_to_0014_lossless",
        "downgrade_0012_single_primary_persistent_id_refused",
    ):
        assert checks.get(name) == "passed", name


def test_backups_restore_into_new_databases_and_manifests_stay_bound(rehearsal) -> None:
    _, report, _ = rehearsal
    checks = _checks(report)
    for name in (
        "backup_restored_to_new_database",
        "restored_storage_identical",
        "source_unchanged_by_restore",
        "restored_reads_with_historical_key",
        "missing_historical_key_refused",
        "wrong_key_refused",
        "old_backup_restored_as_0007",
        "foreign_manifest_refused",
        "fresh_dry_run_allows_maintenance",
    ):
        assert checks.get(name) == "passed", name


def test_each_stateful_downgrade_is_refused_separately_and_keeps_its_data(rehearsal) -> None:
    _, report, _ = rehearsal
    assert report["downgrades"] == {
        "0033->0032": "refused_and_kept",
        "0032->0031": "refused_and_kept",
        "0031->0030": "refused_and_kept",
        "0022->0021": "refused_and_kept",
        "0021->0020": "refused_and_kept",
        "0020->0019": "refused_and_kept",
        "0019->0018": "refused_and_kept",
        "0018->0017": "refused_and_kept",
        "0017->0016": "refused_and_kept",
        "0016->0015": "refused_and_kept",
        "0014->0013": "refused_and_kept",
        "0013->0012": "refused_and_kept",
        "0012->0011": "refused_and_kept",
        "0011->0010": "refused_and_kept",
        "0010->0009": "refused_and_kept",
        "0009->0008": "refused_and_kept",
        "0008->0007": "refused_and_kept",
    }


def test_an_interrupted_send_survives_restore_and_reaches_the_bridge_once(rehearsal) -> None:
    _, report, _ = rehearsal
    checks = _checks(report)
    for name in (
        "send_interrupted_after_receipt",
        "preflight_requires_send_recovery",
        "send_recovered_once",
        "recovery_cleared_send_blocker",
    ):
        assert checks.get(name) == "passed", name
    # Whatever else the conservative scan still blocks is reported, not cleaned away.
    assert isinstance(report["observed"]["preflight_after_recovery"], list)
