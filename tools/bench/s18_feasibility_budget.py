"""Pre-registered F0/F1/F2 feasibility experiment and independent artifact checks."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from s18_experiment import (
    TrialSpec,
    _verify_execution_source,
    run_trial,
    validate_trial,
)
from s18_input import scaled_pressure_input_bundle
from s18_observe import OBJECTIVE_OBSERVATION_SCHEMA_VERSION

SCHEMA = "nsched-s18-feasibility-budget/v1"


def feasibility_specs() -> tuple[TrialSpec, ...]:
    specs = []
    for seed in range(10):
        modes = ("tier_share", "remaining") if seed % 2 == 0 else ("remaining", "tier_share")
        for mode in modes:
            specs.append(
                TrialSpec(
                    trial_id=f"f0-{mode}-s{seed}",
                    factor="baseline",
                    arm_id=mode,
                    baseline_arm_id="tier_share",
                    input_bundle=scaled_pressure_input_bundle(200, 0),
                    search_seed=seed,
                    workers=8,
                    time_limit_s=60,
                    repetition=0,
                    feasibility_budget=mode,
                    required_objective_observation_schema_version=OBJECTIVE_OBSERVATION_SCHEMA_VERSION,
                )
            )
    for group, staff, seconds in (("f1", 50, 30), ("f2", 100, 60)):
        for seed in range(5):
            specs.append(
                TrialSpec(
                    trial_id=f"{group}-remaining-s{seed}",
                    factor="baseline",
                    arm_id="remaining",
                    baseline_arm_id="remaining",
                    input_bundle=scaled_pressure_input_bundle(staff, 0),
                    search_seed=seed,
                    workers=8,
                    time_limit_s=seconds,
                    repetition=0,
                    feasibility_budget="remaining",
                    required_objective_observation_schema_version=OBJECTIVE_OBSERVATION_SCHEMA_VERSION,
                )
            )
    return tuple(specs)


def _write(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    temporary.replace(path)


def initialize_directory(path: Path, source_commit: str) -> dict[str, Any]:
    if path.exists():
        raise ValueError("existing experiment must not be restarted")
    manifest = {
        "schema_version": SCHEMA,
        "source_commit": source_commit,
        "registered_trials": [s.identity(source_commit=source_commit) for s in feasibility_specs()],
        "completion_status": "incomplete",
        "trials": [],
        "files": {},
        "gates": None,
    }
    path.mkdir(parents=True)
    _write(path / "manifest.json", manifest)
    return manifest


def _hashes(path: Path) -> dict[str, str]:
    return {
        p.name: "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(path.iterdir())
        if p.is_file() and p.name != "manifest.json"
    }


def _checkpoint(path: Path, manifest: dict[str, Any]) -> None:
    current = _hashes(path)
    for name, original in manifest["files"].items():
        if current.get(name) != original:
            raise ValueError(f"immutable evidence changed: {name}")
    manifest["files"] = current
    _write(path / "manifest.json", manifest)


def _gates(artifacts: list[dict[str, Any]]) -> dict[str, bool]:
    # Called only after every artifact passes its public independent validator.
    arms = {
        mode: [t for t in artifacts[:20] if t["spec"]["feasibility_budget"] == mode]
        for mode in ("tier_share", "remaining")
    }
    a, b = arms["tier_share"], arms["remaining"]

    def bad(trials: list[dict[str, Any]]) -> int:
        return sum(t["status"] in ("unknown", "error") for t in trials)

    return {
        "G1": True,
        "G2": bad(b) <= bad(a)
        and sum(t["publishable"] for t in b) >= sum(t["publishable"] for t in a),
        "G3": all(
            not left["publishable"] or right["publishable"]
            for left, right in zip(a, b, strict=True)
        ),
        "G4": all(
            t["publishable"]
            and t["run_bundle"]["final_quality"]["workload"]["hours"]["measure_minutes"] == 0
            for t in artifacts[20:]
        ),
        "G5": True,  # Exact equality is required by validate_trial -> budget observation check.
    }


def validate_directory(path: Path) -> dict[str, Any]:
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("schema_version") != SCHEMA:
        raise ValueError("invalid experiment schema")
    source = manifest.get("source_commit")
    specs = feasibility_specs()
    if manifest.get("registered_trials") != [s.identity(source_commit=source) for s in specs]:
        raise ValueError("experiment registration differs")
    if manifest.get("completion_status") not in ("incomplete", "complete"):
        raise ValueError("invalid completion status")
    if manifest.get("files") != _hashes(path):
        raise ValueError("experiment artifact byte hashes differ")
    rows = manifest.get("trials")
    if not isinstance(rows, list) or len(rows) > len(specs):
        raise ValueError("invalid trial inventory")
    expected_names = set()
    artifacts = []
    versions = set()
    for spec, row in zip(specs, rows, strict=False):
        filename = spec.trial_id + ".json"
        if row != {"trial_id": spec.trial_id, "file": filename}:
            raise ValueError("trial order/identity changed")
        expected_names.add(filename)
        artifact = json.loads((path / filename).read_text(encoding="utf-8"))
        if artifact["spec"]["source_commit"] != source:
            raise ValueError("mixed experiment source")
        validate_trial(spec, artifact)
        evidence = artifact["run_bundle"] if artifact["publishable"] else artifact["telemetry"]
        versions.add(evidence["engine_stats"]["ortools_version"])
        artifacts.append(artifact)
    if len(versions) > 1 or set(manifest["files"]) != expected_names:
        raise ValueError("mixed solver versions or unregistered evidence")
    if manifest["completion_status"] == "complete":
        if len(artifacts) != 30 or manifest.get("gates") != _gates(artifacts):
            raise ValueError("false completion or gate judgement")
    elif manifest.get("gates") is not None:
        raise ValueError("incomplete batch cannot declare gates")
    return manifest


def run_batch(path: Path, source_commit: str) -> dict[str, Any]:
    _verify_execution_source(source_commit)
    manifest = initialize_directory(path, source_commit)
    try:
        artifacts = []
        for spec in feasibility_specs():
            _verify_execution_source(source_commit)
            artifact = run_trial(spec, source_commit=source_commit)
            _verify_execution_source(source_commit)
            _write(path / (spec.trial_id + ".json"), artifact)
            manifest["trials"].append({"trial_id": spec.trial_id, "file": spec.trial_id + ".json"})
            artifacts.append(artifact)
            _checkpoint(path, manifest)
            print(
                json.dumps(
                    {
                        "trial": spec.trial_id,
                        "status": artifact["status"],
                        "publishable": artifact["publishable"],
                    }
                ),
                flush=True,
            )
        validate_directory(path)
        _verify_execution_source(source_commit)
        manifest["gates"] = _gates(artifacts)
        manifest["completion_status"] = "complete"
        _checkpoint(path, manifest)
        result = validate_directory(path)
        _verify_execution_source(source_commit)
        return result
    except BaseException as exc:
        manifest["completion_status"] = "incomplete"
        manifest["gates"] = None
        manifest["interruption"] = {"type": type(exc).__name__, "message": str(exc)}
        _write(path / "manifest.json", manifest)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("run", "validate"))
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--source-commit")
    args = parser.parse_args()
    if args.mode == "run":
        if not args.source_commit:
            parser.error("run requires source commit")
        result = run_batch(args.out_dir, args.source_commit)
    else:
        result = validate_directory(args.out_dir)
    print(json.dumps({"completion_status": result["completion_status"], "gates": result["gates"]}))


if __name__ == "__main__":
    main()
