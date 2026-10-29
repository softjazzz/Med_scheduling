"""Pre-registered S18 step-1 observations (not strategy selection)."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from s18_experiment import TrialSpec, _verify_execution_source, run_trial, validate_trial
from s18_input import scaled_pressure_input_bundle

MEASUREMENT_SCALES = (("M2", 50, 30.0), ("M1", 100, 60.0), ("M0", 200, 60.0))
MEASUREMENT_SEARCH_SEEDS = tuple(range(10))
COUNT_INPUTS = ((200, 0), (100, 0), (50, 0), (200, 1), (200, 2), (200, 3), (200, 4))
COUNT_TOTAL_LIMIT_S = 3600.0
COUNT_INPUT_LIMIT_S = 600.0
MEASUREMENT_SCHEMA_VERSION = "nsched-s18-measurement/v1"


def measurement_specs() -> tuple[TrialSpec, ...]:
    """Register exactly M2, M1, M0, with ten search seeds per immutable input."""
    specs = []
    for group, staff, seconds in MEASUREMENT_SCALES:
        bundle = scaled_pressure_input_bundle(staff, 0)
        for seed in MEASUREMENT_SEARCH_SEEDS:
            arm = f"{group.lower()}-search-{seed}"
            specs.append(
                TrialSpec(
                    trial_id=arm,
                    factor="baseline",
                    arm_id=arm,
                    baseline_arm_id=arm,
                    input_bundle=bundle,
                    search_seed=seed,
                    workers=8,
                    time_limit_s=seconds,
                    repetition=0,
                    required_objective_observation_schema_version="nsched-s18-objectives/v2",
                )
            )
    return tuple(specs)


def _registration(source_commit: str) -> dict[str, Any]:
    return {
        "schema_version": MEASUREMENT_SCHEMA_VERSION,
        "source_commit": source_commit,
        "registered_trials": [
            spec.identity(source_commit=source_commit) for spec in measurement_specs()
        ],
        "count_inputs": [{"staff": staff, "data_seed": seed} for staff, seed in COUNT_INPUTS],
        "count_controls": {
            "total_time_limit_s": COUNT_TOTAL_LIMIT_S,
            "input_time_limit_s": COUNT_INPUT_LIMIT_S,
            "per_call_time_limit_s": 60.0,
            "workers": 8,
            "search_seed": 0,
        },
    }


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    temporary.replace(path)


def initialize_measurement_directory(out_dir: Path, *, source_commit: str) -> dict[str, Any]:
    """Persist the complete registration before any trial; never restart a batch."""
    if out_dir.exists():
        raise ValueError("existing measurement directory must not be restarted or overwritten")
    manifest = {
        **_registration(source_commit),
        "completion_status": "incomplete",
        "trial_results": [],
        "count_results": [],
        "files": {},
    }
    out_dir.mkdir(parents=True)
    _write_json(out_dir / "manifest.json", manifest)
    return manifest


def validate_measurement_directory(out_dir: Path) -> dict[str, Any]:
    """Check registration and completion before interpreting any measurement."""
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("measurement manifest must be an object")
    source_commit = manifest.get("source_commit")
    if not isinstance(source_commit, str):
        raise ValueError("measurement registration has no source commit")
    registration = _registration(source_commit)
    if any(manifest.get(key) != value for key, value in registration.items()):
        raise ValueError("measurement registration differs from the approved protocol")
    if manifest.get("completion_status") not in {"incomplete", "complete"}:
        raise ValueError("invalid measurement completion status")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise ValueError("measurement file hashes must be an object")
    for name, digest in files.items():
        if not isinstance(name, str) or Path(name).name != name or name == "manifest.json":
            raise ValueError("measurement hash path must be a local artifact filename")
        path = out_dir / name
        if (
            not path.is_file()
            or digest != "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
        ):
            raise ValueError(f"measurement artifact hash mismatch: {name}")
    registered_files = {
        "supply-audit.json",
        *(f"input-{staff}-seed-{seed}.json" for staff, seed in COUNT_INPUTS),
        *(f"count-{staff}-seed-{seed}.json" for staff, seed in COUNT_INPUTS),
        *(f"{spec.trial_id}.json" for spec in measurement_specs()),
    }
    if set(files) - registered_files:
        raise ValueError("measurement contains unregistered artifact files")
    rows = manifest.get("trial_results")
    specs = measurement_specs()
    if not isinstance(rows, list) or len(rows) > len(specs):
        raise ValueError("invalid measurement trial list")
    for row, spec in zip(rows, specs, strict=False):
        name = f"{spec.trial_id}.json"
        if (
            not isinstance(row, dict)
            or row.get("trial_id") != spec.trial_id
            or row.get("file") != name
            or name not in files
        ):
            raise ValueError("measurement trial order or file identity differs")
        artifact = json.loads((out_dir / name).read_text(encoding="utf-8"))
        validate_trial(spec, artifact)
        if artifact["spec"]["source_commit"] != source_commit or any(
            row.get(key) != artifact[key] for key in ("status", "publishable")
        ):
            raise ValueError("measurement trial result differs from the bound artifact")
    _validate_count_records(out_dir, manifest, files)
    if "supply-audit.json" in files:
        from s18_scaled_audit import validate_scaled_supply_audit_bundle

        audit = json.loads((out_dir / "supply-audit.json").read_text(encoding="utf-8"))
        if audit.get("source_commit") != source_commit:
            raise ValueError("supply audit source differs from the registered implementation")
        validate_scaled_supply_audit_bundle(audit)
    for staff, seed in COUNT_INPUTS:
        name = f"input-{staff}-seed-{seed}.json"
        if name in files and json.loads((out_dir / name).read_text(encoding="utf-8")) != (
            scaled_pressure_input_bundle(staff, seed)
        ):
            raise ValueError("saved pressure input differs from the registered input")
    if manifest["completion_status"] == "complete" and (
        len(manifest.get("trial_results", [])) != 30
        or len(manifest.get("count_results", [])) != 7
        or "supply-audit.json" not in manifest.get("files", {})
        or any(f"input-{staff}-seed-{seed}.json" not in files for staff, seed in COUNT_INPUTS)
    ):
        raise ValueError("measurement cannot be complete without all registered results")
    return manifest


def _validate_count_records(
    out_dir: Path, manifest: Mapping[str, Any], files: Mapping[str, Any]
) -> None:
    from s18_count_relaxation import validate_count_relaxation_bundle

    rows = manifest.get("count_results")
    if not isinstance(rows, list) or len(rows) > len(COUNT_INPUTS):
        raise ValueError("invalid count input list")
    if any(isinstance(row, dict) and row.get("status") == "not_run" for row in rows):
        elapsed = manifest.get("count_elapsed_s")
        if (
            isinstance(elapsed, bool)
            or not isinstance(elapsed, int | float)
            or not math.isfinite(elapsed)
            or elapsed < COUNT_TOTAL_LIMIT_S
        ):
            raise ValueError("count skips require elapsed total deadline evidence")
    if rows and len(manifest["trial_results"]) != 30:
        raise ValueError("count phase cannot precede all registered observation trials")
    for row, (staff, seed) in zip(rows, COUNT_INPUTS, strict=False):
        if not isinstance(row, dict) or (row.get("staff"), row.get("data_seed")) != (staff, seed):
            raise ValueError("count input traversal differs from registration")
        if row.get("status") == "not_run":
            if row.get("file") is not None or row.get("reason") != "count_total_deadline":
                raise ValueError("unstarted count input must declare total deadline")
            continue
        name = f"count-{staff}-seed-{seed}.json"
        if row.get("status") not in {"incomplete", "complete"} or row.get("file") != name:
            raise ValueError("count artifact identity is invalid")
        if name not in files:
            if row["status"] == "incomplete" and manifest["completion_status"] == "incomplete":
                continue  # interruption before the first progress callback
            raise ValueError("count artifact has no byte hash")
        bundle = json.loads((out_dir / name).read_text(encoding="utf-8"))
        if bundle.get("source_commit") != manifest["source_commit"]:
            raise ValueError("count source commit differs from registration")
        controls = bundle.get("parameters", {})
        if any(
            controls.get(key) != value
            for key, value in {
                "per_call_time_limit_s": 60.0,
                "workers": 8,
                "search_seed": 0,
            }.items()
        ):
            raise ValueError("count subsolve controls differ from registration")
        allocation = controls.get("total_time_limit_s")
        if (
            isinstance(allocation, bool)
            or not isinstance(allocation, int | float)
            or not (0 < allocation <= COUNT_INPUT_LIMIT_S)
        ):
            raise ValueError("count input allocation is outside the registered limit")
        validate_count_relaxation_bundle(bundle, scaled_pressure_input_bundle(staff, seed))
        if row["status"] == "complete" and bundle.get("completion_status") != "complete":
            raise ValueError("complete count result has incomplete evidence")
    if manifest["completion_status"] == "complete" and any(
        row.get("status") == "incomplete" for row in rows
    ):
        raise ValueError("complete batch contains incomplete count results")


def record_measurement_trial(
    spec: TrialSpec, out_dir: Path, *, source_commit: str
) -> dict[str, Any]:
    """Run once through the existing strict trial path and keep either outcome."""
    if Path(spec.trial_id).name != spec.trial_id:
        raise ValueError("trial id must be a filename component")
    path = out_dir / f"{spec.trial_id}.json"
    if path.exists():
        raise ValueError("existing trial must not be rerun or overwritten")
    artifact = run_trial(spec, source_commit=source_commit)
    _write_json(path, artifact)
    return {
        "trial_id": spec.trial_id,
        "file": path.name,
        "status": artifact["status"],
        "publishable": artifact["publishable"],
    }


def checkpoint_measurement_directory(
    out_dir: Path, manifest: dict[str, Any], *, progress_file: str | None = None
) -> None:
    """Register new bytes; only the current incomplete count artifact may advance."""
    if progress_file is not None and not (
        manifest["count_results"]
        and manifest["count_results"][-1].get("status") == "incomplete"
        and manifest["count_results"][-1].get("file") == progress_file
    ):
        raise ValueError("only the active incomplete count artifact can change")
    current = {
        path.name: "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(out_dir.glob("*.json"))
        if path.name != "manifest.json"
    }
    for name, original in manifest["files"].items():
        if name != progress_file and current.get(name) != original:
            raise ValueError(f"immutable artifact changed: {name}")
    manifest["files"] = current
    _write_json(out_dir / "manifest.json", manifest)


_checkpoint = checkpoint_measurement_directory


def run_measurement_batch(out_dir: Path, *, source_commit: str) -> dict[str, Any]:
    """Run the registered batch once, serially, preserving every completed artifact."""
    _verify_execution_source(source_commit)
    manifest = initialize_measurement_directory(out_dir, source_commit=source_commit)
    from s18_count_relaxation import (
        CountSolveOptions,
        build_count_relaxation_bundle,
        validate_count_relaxation_bundle,
    )
    from s18_scaled_audit import (
        build_scaled_supply_audit_bundle,
        validate_scaled_supply_audit_bundle,
    )

    try:
        for staff, seed in COUNT_INPUTS:
            _write_json(
                out_dir / f"input-{staff}-seed-{seed}.json",
                scaled_pressure_input_bundle(staff, seed),
            )
        audit = build_scaled_supply_audit_bundle(source_commit=source_commit)
        validate_scaled_supply_audit_bundle(audit)
        _write_json(out_dir / "supply-audit.json", audit)
        _checkpoint(out_dir, manifest)
        for spec in measurement_specs():
            _verify_execution_source(source_commit)
            row = record_measurement_trial(spec, out_dir, source_commit=source_commit)
            manifest["trial_results"].append(row)
            _checkpoint(out_dir, manifest)
            _verify_execution_source(source_commit)
            print(json.dumps(row), flush=True)

        count_started = time.perf_counter()
        for staff, seed in COUNT_INPUTS:
            remaining = COUNT_TOTAL_LIMIT_S - (time.perf_counter() - count_started)
            row = {"staff": staff, "data_seed": seed, "status": "not_run", "file": None}
            manifest["count_results"].append(row)
            if remaining <= 0:
                row["reason"] = "count_total_deadline"
                manifest["count_elapsed_s"] = time.perf_counter() - count_started
                _checkpoint(out_dir, manifest)
                continue
            _verify_execution_source(source_commit)
            input_bundle = scaled_pressure_input_bundle(staff, seed)
            remaining = COUNT_TOTAL_LIMIT_S - (time.perf_counter() - count_started)
            if remaining <= 0:
                row["reason"] = "count_total_deadline"
                manifest["count_elapsed_s"] = time.perf_counter() - count_started
                _checkpoint(out_dir, manifest)
                continue
            path = out_dir / f"count-{staff}-seed-{seed}.json"
            row.update(status="incomplete", file=path.name)
            _checkpoint(out_dir, manifest)

            def save_progress(partial: dict[str, Any], target: Path = path) -> None:
                _write_json(target, partial)
                _checkpoint(out_dir, manifest, progress_file=target.name)

            # Manifest hashing/persistence also consumes the global count budget.
            remaining = COUNT_TOTAL_LIMIT_S - (time.perf_counter() - count_started)
            if remaining <= 0:
                row.update(status="not_run", file=None, reason="count_total_deadline")
                manifest["count_elapsed_s"] = time.perf_counter() - count_started
                _checkpoint(out_dir, manifest)
                continue
            bundle = build_count_relaxation_bundle(
                input_bundle,
                source_commit,
                CountSolveOptions(per_call_time_limit_s=60.0, workers=8, search_seed=0),
                total_time_limit_s=min(COUNT_INPUT_LIMIT_S, remaining),
                progress_callback=save_progress,
            )
            _verify_execution_source(source_commit)
            validate_count_relaxation_bundle(bundle, input_bundle)
            _write_json(path, bundle)
            row["status"] = "complete"
            _checkpoint(out_dir, manifest)
            print(json.dumps(row), flush=True)
        manifest["count_elapsed_s"] = time.perf_counter() - count_started
        _verify_execution_source(source_commit)
        # Run the independent directory validator before declaring completion.
        _checkpoint(out_dir, manifest)
        validate_measurement_directory(out_dir)
        manifest["completion_status"] = "complete"
        _checkpoint(out_dir, manifest)
        return validate_measurement_directory(out_dir)
    except BaseException as exc:
        manifest["completion_status"] = "incomplete"
        manifest["interruption"] = {"type": type(exc).__name__, "message": str(exc)}
        # Preserve registered hashes even if interruption was a byte-integrity failure.
        _write_json(out_dir / "manifest.json", manifest)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("run", "validate"))
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--source-commit")
    args = parser.parse_args()
    if args.mode == "run":
        if not args.source_commit:
            parser.error("run requires --source-commit")
        result = run_measurement_batch(args.out_dir, source_commit=args.source_commit)
    else:
        result = validate_measurement_directory(args.out_dir)
    print(json.dumps({"completion_status": result["completion_status"]}), flush=True)


if __name__ == "__main__":
    main()
