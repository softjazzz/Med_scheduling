"""Freeze the registered 200-person tier validation and its Q1-Q5 judgement."""

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools/bench"))

from s18_large_team import validate_large_team_directory  # noqa: E402

RESULTS = ROOT / "docs/results/s18-large-team-2026-10-24"
SOURCE = "7b1dc6529887b2cbfab18c9bc36a527f6e37a7b4"


def test_frozen_large_team_batch_is_hash_bound_and_passes_every_gate():
    raw = (RESULTS / "manifest.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "9611e98776b4e2ee5c459402cdf92c100133dcd9644d5c2f080304003df4f377"
    )
    manifest = validate_large_team_directory(RESULTS)
    assert manifest["source_commit"] == SOURCE
    assert manifest["protocol_id"] == "registered-200-tier"
    assert manifest["completion_status"] == "complete"
    assert len(manifest["files"]) == 32
    for name, digest in manifest["files"].items():
        content = (RESULTS / name).read_bytes()
        assert b"\r\n" not in content
        assert "sha256:" + hashlib.sha256(content).hexdigest() == digest
    assert manifest["judgement"] == {
        "Q1": True,
        "Q2": True,
        "Q3": True,
        "Q4": True,
        "Q5": True,
        "passed": True,
    }
    main = manifest["results"][:15]
    assert all((row["hours_gap"], row["high_gap"]) == (0, 0) for row in main)
    assert [row["hours_gap"] for row in manifest["results"][15:]] == [418, 1084, 898]
