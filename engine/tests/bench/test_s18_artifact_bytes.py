"""Byte-bound experiment evidence must survive Git checkout unchanged."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_experiment import (  # noqa: E402
    ci_mechanism_specs,
    validate_trial,
    write_trial_artifact,
)


def test_public_trial_writer_uses_lf_before_artifact_hashing(tmp_path):
    spec = ci_mechanism_specs()[0]
    path = tmp_path / "trial.json"
    artifact = write_trial_artifact(spec, path, source_commit="a" * 40)
    raw = path.read_bytes()
    assert b"\r\n" not in raw
    assert raw.endswith(b"\n")
    assert json.loads(raw.decode("utf-8")) == artifact
    validate_trial(spec, artifact)


def test_frozen_byte_bound_artifacts_survive_git_text_filters():
    paths = sorted((ROOT / "docs/results/s18-stage4-rescreen-20261013").rglob("*.json"))
    assert len(paths) == 26
    for path in paths:
        relative = path.relative_to(ROOT).as_posix()
        hashes = []
        for option in ("--no-filters", f"--path={relative}"):
            result = subprocess.run(
                ["git", "hash-object", option, "--", str(path)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=True,
            )
            hashes.append(result.stdout.strip())
        assert hashes[0] == hashes[1], f"Git would alter frozen artifact bytes: {relative}"
