"""Pre-registered S18 decisive spike (task book 2026-10-24, revision 1): E1, E2, E3.

E1 audits the frozen 200-person input P and its balanced variant B. E2 runs the
production default solve on both at 60/300 s (search seeds 0-2) plus P seed 0 at 1200
s. E3 plans per-member counts (phase one) and solves the pinned schedule variants
(phase two, 120 s), rescoring every returned roster on the original input. The batch is
diagnostic only: no production default changes and no strategy is selected here.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from s18_count_relaxation import CountSolveOptions
from s18_experiment import TrialSpec, _verify_execution_source, run_trial, validate_trial
from s18_supply_audit import audit_input_bundle
from s18_two_phase import (
    PLAN_LEVELS,
    Level,
    _options_record,
    plan_sha256,
    rescore_trial,
    run_phase_one,
    schedule_variant_bundle,
    validate_phase_one,
    validate_schedule_variant,
)

SPIKE_SCHEMA_VERSION = "nsched-s18-spike/v1"
OBJECTIVES_V2 = "nsched-s18-objectives/v2"


@dataclass(frozen=True)
class SpikeProtocol:
    protocol_id: str
    inputs: Mapping[str, Mapping[str, Any]]  # role ("P"/"B") -> input bundle
    e2: tuple[tuple[str, int, float], ...]  # (role, search seed, seconds) in run order
    e3: tuple[tuple[Level, str, int], ...]  # (level, role, search seed) in run order
    e3_seconds: float
    workers: int
    plan_options: CountSolveOptions

    def e2_specs(self) -> tuple[TrialSpec, ...]:
        return tuple(
            _spec(
                f"e2-{role}-s{seed}-t{int(seconds)}", self.inputs[role], seed, seconds, self.workers
            )
            for role, seed, seconds in self.e2
        )

    def e3_spec(self, level: Level, role: str, seed: int, variant: Mapping[str, Any]) -> TrialSpec:
        return _spec(e3_trial_id(level, role, seed), variant, seed, self.e3_seconds, self.workers)

    def registration(self, source_commit: str) -> dict[str, Any]:
        return {
            "schema_version": SPIKE_SCHEMA_VERSION,
            "protocol_id": self.protocol_id,
            "source_commit": source_commit,
            "inputs": {
                role: {"case_id": bundle["case_id"], "fingerprint": bundle["fingerprint"]}
                for role, bundle in sorted(self.inputs.items())
            },
            "e2_trials": [spec.identity(source_commit=source_commit) for spec in self.e2_specs()],
            "e3_trials": [
                {"level": level, "role": role, "search_seed": seed, "time_limit_s": self.e3_seconds}
                for level, role, seed in self.e3
            ],
            "workers": self.workers,
            "plan_options": {
                "per_call_time_limit_s": self.plan_options.per_call_time_limit_s,
                "workers": self.plan_options.workers,
                "search_seed": self.plan_options.search_seed,
            },
        }


def _spec(
    trial_id: str, bundle: Mapping[str, Any], seed: int, seconds: float, workers: int
) -> TrialSpec:
    return TrialSpec(
        trial_id=trial_id,
        factor="baseline",
        arm_id=trial_id,
        baseline_arm_id=trial_id,
        input_bundle=bundle,
        search_seed=seed,
        workers=workers,
        time_limit_s=seconds,
        repetition=0,
        required_objective_observation_schema_version=OBJECTIVES_V2,
        feasibility_budget="tier_share",
    )


def e3_trial_id(level: str, role: str, seed: int) -> str:
    return f"e3-{role}-{level}-s{seed}"


def registered_protocol() -> SpikeProtocol:
    from s18_input import scaled_pressure_input_bundle
    from s18_spike_inputs import balanced_input_bundle

    e2 = tuple(
        (role, seed, seconds)
        for seed in range(3)
        for role in ("P", "B")
        for seconds in (60.0, 300.0)
    ) + (("P", 0, 1200.0),)
    e3: list[tuple[Level, str, int]] = []
    for seed in range(3):
        for role in ("P", "B"):
            e3.append(("L-a", role, seed))
    for role in ("P", "B"):
        e3.append(("L-b", role, 0))
    return SpikeProtocol(
        protocol_id="registered-200",
        inputs={"P": scaled_pressure_input_bundle(200, 0), "B": balanced_input_bundle(200, 0)},
        e2=e2,
        e3=tuple(e3),
        e3_seconds=120.0,
        workers=8,
        plan_options=CountSolveOptions(per_call_time_limit_s=60.0, workers=8, search_seed=0),
    )


def ci_protocol() -> SpikeProtocol:
    """Thirty-person stand-in exercising the same code path in seconds (tests only)."""
    from s18_cases import balanced_input_bundle, ci_pressure_input_bundle

    return SpikeProtocol(
        protocol_id="ci-30",
        inputs={"P": ci_pressure_input_bundle(), "B": balanced_input_bundle()},
        e2=(("P", 0, 2.0), ("B", 0, 2.0)),
        e3=(("L-a", "P", 0), ("L-a", "B", 0), ("L-b", "P", 0)),
        e3_seconds=2.0,
        workers=1,
        plan_options=CountSolveOptions(per_call_time_limit_s=10.0, workers=1, search_seed=0),
    )


PROTOCOLS = {"registered-200": registered_protocol, "ci-30": ci_protocol}


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    temporary.replace(path)


def _read(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must hold a JSON object")
    return value


def _read_registered(out_dir: Path, files: Mapping[str, Any], name: str) -> dict[str, Any]:
    if name not in files:
        raise ValueError(f"required artifact is not hash registered: {name}")
    return _read(out_dir / name)


def _validate_artifact_files(out_dir: Path, files: Mapping[str, Any], allowed: set[str]) -> None:
    if set(files) - allowed:
        raise ValueError("manifest registers unexpected artifacts")
    if {path.name for path in out_dir.iterdir()} != set(files) | {"manifest.json"}:
        raise ValueError("actual artifact directory differs from hash registration")
    for name, digest in files.items():
        path = out_dir / name
        if not path.is_file() or _digest(path) != digest:
            raise ValueError(f"artifact hash mismatch: {name}")


def _digest(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _checkpoint(out_dir: Path, manifest: dict[str, Any], new_files: Sequence[str]) -> None:
    """Register new artifacts; already registered bytes may never change."""
    for name, digest in manifest["files"].items():
        if _digest(out_dir / name) != digest:
            raise ValueError(f"immutable spike artifact changed: {name}")
    for name in new_files:
        if name in manifest["files"]:
            raise ValueError(f"spike artifact already registered: {name}")
        manifest["files"][name] = _digest(out_dir / name)
    _write_json(out_dir / "manifest.json", manifest)


def _new_file(out_dir: Path, name: str, value: Mapping[str, Any]) -> str:
    path = out_dir / name
    if path.exists():
        raise ValueError(f"spike artifact must not be overwritten: {name}")
    _write_json(path, value)
    return name


def run_spike(
    out_dir: Path, *, source_commit: str, protocol: SpikeProtocol | None = None
) -> dict[str, Any]:
    """Run the registered batch once, serially; never restart an existing directory."""
    protocol = protocol or registered_protocol()
    _verify_execution_source(source_commit)
    if out_dir.exists():
        raise ValueError("existing spike directory must not be restarted or overwritten")
    out_dir.mkdir(parents=True)
    manifest: dict[str, Any] = {
        **protocol.registration(source_commit),
        "completion_status": "incomplete",
        "e1": None,
        "e2_results": [],
        "e3_plans": {},
        "e3_results": [],
        "files": {},
    }
    _write_json(out_dir / "manifest.json", manifest)
    try:
        names = [
            _new_file(out_dir, f"input-{role}.json", bundle)
            for role, bundle in sorted(protocol.inputs.items())
        ]
        audits = {
            role: audit_input_bundle(bundle).to_dict()
            for role, bundle in sorted(protocol.inputs.items())
        }
        names.append(_new_file(out_dir, "supply-audit.json", {"audits": audits}))
        manifest["e1"] = {"file": "supply-audit.json"}
        _checkpoint(out_dir, manifest, names)
        for spec in protocol.e2_specs():
            _verify_execution_source(source_commit)
            artifact = run_trial(spec, source_commit=source_commit)
            name = _new_file(out_dir, f"{spec.trial_id}.json", artifact)
            manifest["e2_results"].append(
                {"trial_id": spec.trial_id, "file": name, "status": artifact["status"]}
            )
            _checkpoint(out_dir, manifest, [name])
            print(json.dumps(manifest["e2_results"][-1]), flush=True)
        variants: dict[tuple[str, str], Mapping[str, Any]] = {}
        for role in sorted({role for _, role, _ in protocol.e3}):
            _verify_execution_source(source_commit)
            bundle = protocol.inputs[role]
            plan = run_phase_one(bundle, options=protocol.plan_options)
            validate_phase_one(plan, bundle)
            new = [_new_file(out_dir, f"e3-plan-{role}.json", plan)]
            manifest["e3_plans"][role] = {
                "file": new[0],
                "has_targets": plan["targets"] is not None,
            }
            if plan["targets"] is not None:
                levels: list[Level] = [
                    level
                    for level in PLAN_LEVELS
                    if (level, role) in {(lv, r) for lv, r, _ in protocol.e3}
                ]
                for level in levels:
                    variant = schedule_variant_bundle(
                        bundle, plan["targets"], level=level, plan_digest=plan_sha256(plan)
                    )
                    variants[(role, level)] = variant
                    new.append(_new_file(out_dir, f"e3-variant-{role}-{level}.json", variant))
            _checkpoint(out_dir, manifest, new)
            print(json.dumps({"plan": role, **manifest["e3_plans"][role]}), flush=True)
        for level, role, seed in protocol.e3:
            trial_id = e3_trial_id(level, role, seed)
            variant = variants.get((role, level))
            if variant is None:
                manifest["e3_results"].append(
                    {"trial_id": trial_id, "file": None, "status": "not_run", "reason": "no_plan"}
                )
                _checkpoint(out_dir, manifest, [])
                continue
            _verify_execution_source(source_commit)
            spec = protocol.e3_spec(level, role, seed, variant)
            artifact = run_trial(spec, source_commit=source_commit)
            name = _new_file(out_dir, f"{trial_id}.json", artifact)
            rescore = rescore_trial(protocol.inputs[role], artifact)
            new = [name]
            row: dict[str, Any] = {
                "trial_id": trial_id,
                "file": name,
                "status": artifact["status"],
                "rescore_file": None,
            }
            if rescore is not None:
                row["rescore_file"] = _new_file(out_dir, f"{trial_id}-rescore.json", rescore)
                new.append(row["rescore_file"])
            manifest["e3_results"].append(row)
            _checkpoint(out_dir, manifest, new)
            print(json.dumps(row), flush=True)
        _verify_execution_source(source_commit)
        validate_spike_directory(out_dir)
        manifest["completion_status"] = "complete"
        _checkpoint(out_dir, manifest, [])
        return validate_spike_directory(out_dir)
    except BaseException as exc:
        manifest["completion_status"] = "incomplete"
        manifest["interruption"] = {"type": type(exc).__name__, "message": str(exc)}
        _write_json(out_dir / "manifest.json", manifest)
        raise


def validate_spike_directory(out_dir: Path) -> dict[str, Any]:
    """Recheck registration, bytes, every trial, plan, variant, and rescoring."""
    manifest = _read(out_dir / "manifest.json")
    protocol_factory = PROTOCOLS.get(manifest.get("protocol_id", ""))
    if protocol_factory is None:
        raise ValueError("spike manifest names an unknown protocol")
    protocol = protocol_factory()
    source_commit = manifest.get("source_commit")
    if not isinstance(source_commit, str):
        raise ValueError("spike manifest has no source commit")
    registration = protocol.registration(source_commit)
    if any(manifest.get(key) != value for key, value in registration.items()):
        raise ValueError("spike registration differs from the approved protocol")
    if manifest.get("completion_status") not in {"incomplete", "complete"}:
        raise ValueError("invalid spike completion status")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise ValueError("spike file hashes must be an object")
    allowed = {f"input-{role}.json" for role in protocol.inputs} | {"supply-audit.json"}
    allowed |= {f"{spec.trial_id}.json" for spec in protocol.e2_specs()}
    for level, role, seed in protocol.e3:
        trial_id = e3_trial_id(level, role, seed)
        allowed |= {f"e3-plan-{role}.json", f"e3-variant-{role}-{level}.json"}
        allowed |= {f"{trial_id}.json", f"{trial_id}-rescore.json"}
    _validate_artifact_files(out_dir, files, allowed)
    referenced: set[str] = set()
    for role, bundle in protocol.inputs.items():
        name = f"input-{role}.json"
        if (name in files or manifest.get("e1") is not None) and _read_registered(
            out_dir, files, name
        ) != dict(bundle):
            raise ValueError("saved spike input differs from the registered input")
        if name in files:
            referenced.add(name)
    if manifest.get("e1") is not None:
        referenced.add("supply-audit.json")
        audits = _read_registered(out_dir, files, "supply-audit.json")["audits"]
        expected = {
            role: audit_input_bundle(bundle).to_dict() for role, bundle in protocol.inputs.items()
        }
        if audits != expected:
            raise ValueError("spike supply audit differs from independent recomputation")
    rows = manifest.get("e2_results")
    specs = protocol.e2_specs()
    if not isinstance(rows, list) or len(rows) > len(specs):
        raise ValueError("invalid spike E2 result list")
    if rows and manifest.get("e1") is None:
        raise ValueError("spike trials require registered inputs and supply audit")
    for row, spec in zip(rows, specs, strict=False):
        if row.get("trial_id") != spec.trial_id or row.get("file") != f"{spec.trial_id}.json":
            raise ValueError("spike E2 order or file identity differs")
        artifact = _read_registered(out_dir, files, row["file"])
        referenced.add(row["file"])
        validate_trial(spec, artifact)
        if (
            artifact["spec"]["source_commit"] != source_commit
            or row["status"] != artifact["status"]
        ):
            raise ValueError("spike E2 row differs from its bound artifact")
    if (manifest.get("e3_plans") or manifest.get("e3_results")) and len(rows) != len(specs):
        raise ValueError("spike E3 cannot start before every E2 trial")
    plans: dict[str, Mapping[str, Any]] = {}
    for role, entry in (manifest.get("e3_plans") or {}).items():
        bundle = protocol.inputs[role]
        plan = _read_registered(out_dir, files, f"e3-plan-{role}.json")
        referenced.add(f"e3-plan-{role}.json")
        validate_phase_one(plan, bundle)
        if entry != {"file": f"e3-plan-{role}.json", "has_targets": plan["targets"] is not None}:
            raise ValueError("spike plan row differs from its artifact")
        if plan["parameters"] != _options_record(protocol.plan_options):
            raise ValueError("spike plan parameters differ from registration")
        if plan["targets"] is not None:
            for level in PLAN_LEVELS:
                if any(lv == level and r == role for lv, r, _ in protocol.e3):
                    name = f"e3-variant-{role}-{level}.json"
                    variant = _read_registered(out_dir, files, name)
                    validate_schedule_variant(
                        bundle, plan["targets"], variant, plan_digest=plan_sha256(plan)
                    )
                    referenced.add(name)
        plans[role] = plan
    e3_rows = manifest.get("e3_results")
    if not isinstance(e3_rows, list) or len(e3_rows) > len(protocol.e3):
        raise ValueError("invalid spike E3 result list")
    for row, (level, role, seed) in zip(e3_rows, protocol.e3, strict=False):
        trial_id = e3_trial_id(level, role, seed)
        plan = plans.get(role)
        if plan is None or row.get("trial_id") != trial_id:
            raise ValueError("spike E3 order differs from registration")
        if plan["targets"] is None:
            if row != {
                "trial_id": trial_id,
                "file": None,
                "status": "not_run",
                "reason": "no_plan",
            }:
                raise ValueError("spike E3 without a plan must be declared not run")
            continue
        variant = _read_registered(out_dir, files, f"e3-variant-{role}-{level}.json")
        validate_schedule_variant(
            protocol.inputs[role], plan["targets"], variant, plan_digest=plan_sha256(plan)
        )
        artifact = _read_registered(out_dir, files, f"{trial_id}.json")
        referenced.add(f"{trial_id}.json")
        if artifact.get("spec", {}).get("source_commit") != source_commit:
            raise ValueError("spike E3 trial is bound to another commit")
        validate_trial(protocol.e3_spec(level, role, seed, variant), artifact)
        if row.get("file") != f"{trial_id}.json" or row.get("status") != artifact["status"]:
            raise ValueError("spike E3 row differs from its bound artifact")
        rescore = rescore_trial(protocol.inputs[role], artifact)
        if rescore is None:
            if row.get("rescore_file") is not None:
                raise ValueError("unpublishable spike E3 trial cannot carry a rescoring")
            continue
        if row.get("rescore_file") != f"{trial_id}-rescore.json":
            raise ValueError("publishable spike E3 trial lacks its rescoring")
        if _read_registered(out_dir, files, row["rescore_file"]) != rescore:
            raise ValueError("spike rescoring differs from independent recomputation")
        referenced.add(row["rescore_file"])
        if rescore["hard_violations"] != 0:
            raise ValueError("spike E3 roster violates an original hard rule")
        planned = plan["capped_high"]["measures"]
        for rule_id in _pinned_rule_ids(plan, level):
            if rescore["soft_measures"][rule_id] != planned[rule_id]:
                raise ValueError(f"pinned measure {rule_id} differs from the phase-one plan")
    if set(files) != referenced:
        raise ValueError("registered artifacts differ from recorded spike progress")
    if manifest["completion_status"] == "complete" and (
        manifest.get("e1") is None or len(rows) != len(specs) or len(e3_rows) != len(protocol.e3)
    ):
        raise ValueError("spike cannot be complete without every registered result")
    return manifest


def _pinned_rule_ids(plan: Mapping[str, Any], level: str) -> tuple[str, ...]:
    """L-b pins work days (hence T09 minutes); L-a also pins the all-date fairness rule."""
    workload = (plan["workload_rule_id"],)
    return workload + ((plan["fairness_rule_id"],) if level == "L-a" else ())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("run", "validate"))
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--source-commit")
    args = parser.parse_args()
    if args.mode == "run":
        if not args.source_commit:
            parser.error("run requires --source-commit")
        result = run_spike(args.out_dir, source_commit=args.source_commit)
    else:
        result = validate_spike_directory(args.out_dir)
    print(json.dumps({"completion_status": result["completion_status"]}), flush=True)


if __name__ == "__main__":
    main()
