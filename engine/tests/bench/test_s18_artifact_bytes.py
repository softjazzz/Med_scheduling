"""Byte-bound experiment evidence must survive Git checkout unchanged."""

import hashlib
import json
import os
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


def _legacy_artifacts():
    inventory = json.loads(
        (
            ROOT / "docs/specs/S18-solver-quality-baseline/legacy-artifact-bytes-2026-10-24.json"
        ).read_text(encoding="utf-8")
    )
    assert inventory["schema_version"] == "nsched-s18-legacy-bytes/v1"
    assert len(inventory["artifacts"]) == 44
    return inventory["artifacts"]


def test_legacy_artifact_bytes_survive_git_clean_filters():
    for relative, digest in _legacy_artifacts().items():
        path = ROOT / relative
        raw = path.read_bytes()
        assert "sha256:" + hashlib.sha256(raw).hexdigest() == digest
        hashes = [
            subprocess.run(
                ["git", "hash-object", option, "--", str(path)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            for option in ("--no-filters", f"--path={relative}")
        ]
        assert hashes[0] == hashes[1], f"Git would alter legacy bytes: {relative}"


def test_legacy_artifacts_and_screening_hashes_survive_clean_checkout(tmp_path):
    artifacts = _legacy_artifacts()
    # Exercise actual Git filters without changing the developer's index or checkout.
    env = {**os.environ, "GIT_INDEX_FILE": str(tmp_path / "index")}

    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=ROOT, env=env, capture_output=True, text=True, check=True
        )

    git("read-tree", "HEAD")
    git("add", "--renormalize", "--", ".gitattributes", *artifacts)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    git(
        "-c",
        "core.autocrlf=false",
        "checkout-index",
        f"--prefix={checkout.as_posix()}/",
        "--",
        *artifacts,
    )
    for relative, digest in artifacts.items():
        raw = (checkout / relative).read_bytes()
        assert "sha256:" + hashlib.sha256(raw).hexdigest() == digest, relative
    manifest = json.loads(
        (checkout / "docs/results/s18-stage4-screening-manifest.json").read_bytes()
    )
    assert len(manifest["trials"]) == 24
    for trial in manifest["trials"]:
        raw = (checkout / trial["artifact_path"]).read_bytes()
        assert "sha256:" + hashlib.sha256(raw).hexdigest() == trial["artifact_sha256"]
