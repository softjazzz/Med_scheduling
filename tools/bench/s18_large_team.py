"""Pre-registered validation of the 200-person background tier (task book 2026-10-24).

Main set: balanced 200-person inputs B1-B5 (data seeds 1-5) x search seeds 0-2 at 300 s;
control set: short-staffed inputs P1-P3 x search seed 0, judged on reliability only.
Every roster is rescored independently on its input; Q1-Q5 are recomputed from the
saved artifacts by the directory validator. Passing never changes production here.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from s18_count_relaxation import (
    CountSolveOptions,
    _encode_result,
    build_count_relaxation,
    solve_count_relaxation,
)
from s18_count_validation import _allowed_domains, _date_classes, _validate_result
from s18_experiment import TrialSpec, _verify_execution_source, run_trial, validate_trial
from s18_observe import _decode_roster
from s18_quality import quality_report
from s18_spike import (
    _checkpoint,
    _new_file,
    _read,
    _read_registered,
    _spec,
    _validate_artifact_files,
    _write_json,
)
from s18_supply_audit import audit_input_bundle
from s18_two_phase import _options_record, _problem, _workload, rescore_roster

LARGE_TEAM_SCHEMA_VERSION = "nsched-s18-large-team/v1"
BOUND_SCHEMA_VERSION = "nsched-s18-large-team-bound/v1"


@dataclass(frozen=True)
class Thresholds:
    """Section 2.2 of the task book; product lines, not fitted to observations."""

    hours_gap_each: int = 2880
    hours_gap_median: int = 960
    high_gap_each: int = 600
    high_gap_median: int = 240
    engine_s: float = 310.0
    first_solution_s: float = 60.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "hours_gap_each": self.hours_gap_each,
            "hours_gap_median": self.hours_gap_median,
            "high_gap_each": self.high_gap_each,
            "high_gap_median": self.high_gap_median,
            "engine_s": self.engine_s,
            "first_solution_s": self.first_solution_s,
        }


@dataclass(frozen=True)
class LargeTeamProtocol:
    protocol_id: str
    main: Mapping[str, Mapping[str, Any]]  # role ("B1"...) -> input bundle
    control: Mapping[str, Mapping[str, Any]]  # role ("P1"...) -> input bundle
    main_seeds: tuple[int, ...]
    control_seeds: tuple[int, ...]
    seconds: float
    workers: int
    bound_options: CountSolveOptions
    spread_limits: Mapping[str, int]  # Q4: fairness rule id -> max actual spread
    thresholds: Thresholds

    def inputs(self) -> dict[str, Mapping[str, Any]]:
        return {**self.main, **self.control}

    def trials(self) -> tuple[tuple[str, int], ...]:
        """(role, search seed) in run order: main by data seed then search seed, then controls."""
        return tuple((role, seed) for role in self.main for seed in self.main_seeds) + tuple(
            (role, seed) for role in self.control for seed in self.control_seeds
        )

    def spec(self, role: str, seed: int) -> TrialSpec:
        return _spec(trial_id(role, seed), self.inputs()[role], seed, self.seconds, self.workers)

    def registration(self, source_commit: str) -> dict[str, Any]:
        return {
            "schema_version": LARGE_TEAM_SCHEMA_VERSION,
            "protocol_id": self.protocol_id,
            "source_commit": source_commit,
            "inputs": {
                role: {
                    "set": "main" if role in self.main else "control",
                    "case_id": bundle["case_id"],
                    "fingerprint": bundle["fingerprint"],
                }
                for role, bundle in self.inputs().items()
            },
            "trials": [
                self.spec(role, seed).identity(source_commit=source_commit)
                for role, seed in self.trials()
            ],
            "bound_options": _options_record(self.bound_options),
            "spread_limits": dict(sorted(self.spread_limits.items())),
            "thresholds": self.thresholds.to_dict(),
        }


def trial_id(role: str, seed: int) -> str:
    return f"lt-{role}-s{seed}"


def registered_protocol() -> LargeTeamProtocol:
    from s18_input import scaled_pressure_input_bundle
    from s18_spike_inputs import balanced_input_bundle

    return LargeTeamProtocol(
        protocol_id="registered-200-tier",
        main={f"B{seed}": balanced_input_bundle(200, seed) for seed in range(1, 6)},
        control={f"P{seed}": scaled_pressure_input_bundle(200, seed) for seed in range(1, 4)},
        main_seeds=(0, 1, 2),
        control_seeds=(0,),
        seconds=300.0,
        workers=8,
        bound_options=CountSolveOptions(per_call_time_limit_s=60.0, workers=8, search_seed=0),
        spread_limits={"fair-nights": 3, "fair-weekends": 2},
        thresholds=Thresholds(),
    )


def ci_protocol() -> LargeTeamProtocol:
    """Thirty-person stand-in exercising the same code path in seconds (tests only)."""
    from s18_cases import balanced_input_bundle, ci_pressure_input_bundle

    return LargeTeamProtocol(
        protocol_id="ci-30",
        main={"B1": balanced_input_bundle()},
        control={"P1": ci_pressure_input_bundle()},
        main_seeds=(0, 1),
        control_seeds=(0,),
        seconds=2.0,
        workers=1,
        bound_options=CountSolveOptions(per_call_time_limit_s=10.0, workers=1, search_seed=0),
        spread_limits={"fair-shifts": 3, "fair-weekends": 2},
        thresholds=Thresholds(),
    )


PROTOCOLS = {"registered-200-tier": registered_protocol, "ci-30": ci_protocol}


def run_bound(bundle: Mapping[str, Any], options: CountSolveOptions) -> dict[str, Any]:
    """Uncapped high-objective count bound (the Q3 reference) for one main input."""
    relaxation = build_count_relaxation(_problem(bundle))
    result = solve_count_relaxation(relaxation, objective="high", options=options)
    return {
        "schema_version": BOUND_SCHEMA_VERSION,
        "input": {"case_id": bundle["case_id"], "fingerprint": bundle["fingerprint"]},
        "parameters": _options_record(options),
        "lb_high": _encode_result(relaxation, result),
    }


def validate_bound(bound: Mapping[str, Any], bundle: Mapping[str, Any]) -> None:
    problem = _problem(bundle)
    if bound.get("schema_version") != BOUND_SCHEMA_VERSION:
        raise ValueError("unsupported large-team bound schema")
    if bound.get("input") != {"case_id": bundle["case_id"], "fingerprint": bundle["fingerprint"]}:
        raise ValueError("large-team bound is bound to another input")
    parameters = bound.get("parameters")
    if not isinstance(parameters, Mapping):
        raise ValueError("large-team bound has no parameters")
    _validate_result(
        bound.get("lb_high"),
        problem,
        _allowed_domains(problem),
        _date_classes(problem),
        objective="high",
        run_parameters=parameters,
    )


def lower_high(bound: Mapping[str, Any]) -> int | None:
    """Proven value when optimal, else the rounded-up bound; ``None`` when neither exists."""
    result = bound["lb_high"]
    if result["status"] == "OPTIMAL" and isinstance(result["best_value"], int):
        return result["best_value"]
    if isinstance(result["bound"], int | float):
        return math.ceil(result["bound"])
    return None


def trial_metrics(
    bundle: Mapping[str, Any],
    artifact: Mapping[str, Any],
    *,
    lb_high: int | None,
    spread_rule_ids: Sequence[str],
) -> dict[str, Any]:
    """Rescore one artifact independently on its own input."""
    row: dict[str, Any] = {
        "status": artifact["status"],
        "publishable": artifact.get("publishable") is True,
        "hard_violations": None,
        "hours_gap": None,
        "high_gap": None,
        "spreads": None,
        "engine_s": None,
        "first_solution_s": None,
    }
    if not row["publishable"]:
        row["engine_s"] = artifact["telemetry"]["engine_stats"].get("engine_wall_time_s")
        return row
    problem = _problem(bundle)
    run_bundle = artifact["run_bundle"]
    final = next(item for item in reversed(run_bundle["snapshots"]) if item["kind"] == "final")
    roster = _decode_roster(
        problem, final["roster"], label="final", encoding=run_bundle.get("roster_encoding", "cells")
    )
    rescore = rescore_roster(bundle, roster)
    audit = audit_input_bundle(bundle)
    workload_id = _workload(problem)[0]
    lb_hours = next(
        item.lower_bound_minutes for item in audit.workload_rules if item.rule_id == workload_id
    )
    row["hard_violations"] = rescore["hard_violations"]
    if rescore["hard_violations"] == 0:
        quality = quality_report(problem, roster, rescore["soft_measures"], audit)
        row["spreads"] = {
            rule_id: quality["fairness"][rule_id]["actual_spread"] for rule_id in spread_rule_ids
        }
    if lb_hours is not None:
        row["hours_gap"] = rescore["soft_measures"][workload_id] - lb_hours
    if lb_high is not None:
        row["high_gap"] = rescore["objective_vector"]["high"] - lb_high
    row["engine_s"] = run_bundle["engine_stats"]["engine_wall_time_s"]
    row["first_solution_s"] = run_bundle["solver_calls"][0]["first_solution_wall_time_s"]
    return row


def judge(
    main_rows: Sequence[Mapping[str, Any]],
    control_rows: Sequence[Mapping[str, Any]],
    *,
    spread_limits: Mapping[str, int],
    thresholds: Thresholds,
) -> dict[str, bool]:
    """Q1-Q5 of section 2.2; any unmeasurable value fails its gate."""
    t = thresholds
    rows = [*main_rows, *control_rows]

    def each(values: list[Any], limit: float) -> bool:
        return bool(values) and all(isinstance(v, int | float) and v <= limit for v in values)

    def median_ok(values: list[Any], limit: float) -> bool:
        return each(values, math.inf) and statistics.median(values) <= limit

    hours = [row["hours_gap"] for row in main_rows]
    high = [row["high_gap"] for row in main_rows]
    gates = {
        "Q1": bool(rows)
        and all(
            row["publishable"]
            and row["status"] not in {"unknown", "error"}
            and row["hard_violations"] == 0
            for row in rows
        ),
        "Q2": each(hours, t.hours_gap_each) and median_ok(hours, t.hours_gap_median),
        "Q3": each(high, t.high_gap_each) and median_ok(high, t.high_gap_median),
        "Q4": bool(main_rows)
        and all(
            isinstance(row["spreads"], Mapping)
            and all(row["spreads"].get(rule) is not None for rule in spread_limits)
            and all(row["spreads"][rule] <= limit for rule, limit in spread_limits.items())
            for row in main_rows
        ),
        "Q5": each([row["engine_s"] for row in rows], t.engine_s)
        and each([row["first_solution_s"] for row in rows], t.first_solution_s),
    }
    gates["passed"] = all(gates.values())
    return gates


def run_large_team(
    out_dir: Path, *, source_commit: str, protocol: LargeTeamProtocol | None = None
) -> dict[str, Any]:
    """Run the registered batch once, serially; never restart an existing directory."""
    protocol = protocol or registered_protocol()
    _verify_execution_source(source_commit)
    if out_dir.exists():
        raise ValueError("existing large-team directory must not be restarted or overwritten")
    out_dir.mkdir(parents=True)
    manifest: dict[str, Any] = {
        **protocol.registration(source_commit),
        "completion_status": "incomplete",
        "audit": None,
        "bounds": {},
        "results": [],
        "judgement": None,
        "files": {},
    }
    _write_json(out_dir / "manifest.json", manifest)
    try:
        inputs = protocol.inputs()
        names = [
            _new_file(out_dir, f"input-{role}.json", bundle) for role, bundle in inputs.items()
        ]
        audits = {role: audit_input_bundle(bundle).to_dict() for role, bundle in inputs.items()}
        names.append(_new_file(out_dir, "supply-audit.json", {"audits": audits}))
        manifest["audit"] = {"file": "supply-audit.json"}
        _checkpoint(out_dir, manifest, names)
        bounds: dict[str, Mapping[str, Any]] = {}
        for role, bundle in protocol.main.items():
            _verify_execution_source(source_commit)
            bounds[role] = run_bound(bundle, protocol.bound_options)
            validate_bound(bounds[role], bundle)
            name = _new_file(out_dir, f"bound-{role}.json", bounds[role])
            manifest["bounds"][role] = {"file": name, "lb_high": lower_high(bounds[role])}
            _checkpoint(out_dir, manifest, [name])
            print(json.dumps({"bound": role, **manifest["bounds"][role]}), flush=True)
        for role, seed in protocol.trials():
            _verify_execution_source(source_commit)
            spec = protocol.spec(role, seed)
            artifact = run_trial(spec, source_commit=source_commit)
            name = _new_file(out_dir, f"{spec.trial_id}.json", artifact)
            lb = lower_high(bounds[role]) if role in bounds else None
            row = {
                "trial_id": spec.trial_id,
                "file": name,
                **trial_metrics(
                    inputs[role],
                    artifact,
                    lb_high=lb,
                    spread_rule_ids=sorted(protocol.spread_limits),
                ),
            }
            manifest["results"].append(row)
            _checkpoint(out_dir, manifest, [name])
            print(json.dumps(row), flush=True)
        manifest["judgement"] = _judge_manifest(protocol, manifest["results"])
        _checkpoint(out_dir, manifest, [])
        _verify_execution_source(source_commit)
        validate_large_team_directory(out_dir)
        manifest["completion_status"] = "complete"
        _checkpoint(out_dir, manifest, [])
        return validate_large_team_directory(out_dir)
    except BaseException as exc:
        manifest["completion_status"] = "incomplete"
        manifest["interruption"] = {"type": type(exc).__name__, "message": str(exc)}
        _write_json(out_dir / "manifest.json", manifest)
        raise


def _judge_manifest(
    protocol: LargeTeamProtocol, results: Sequence[Mapping[str, Any]]
) -> dict[str, bool]:
    main = [row for row in results if row["trial_id"].split("-")[1] in protocol.main]
    control = [row for row in results if row["trial_id"].split("-")[1] in protocol.control]
    return judge(
        main, control, spread_limits=protocol.spread_limits, thresholds=protocol.thresholds
    )


def validate_large_team_directory(out_dir: Path) -> dict[str, Any]:
    """Recheck registration, bytes, every trial, bound, metric row, and the judgement."""
    manifest = _read(out_dir / "manifest.json")
    factory = PROTOCOLS.get(manifest.get("protocol_id", ""))
    if factory is None:
        raise ValueError("large-team manifest names an unknown protocol")
    protocol = factory()
    source_commit = manifest.get("source_commit")
    if not isinstance(source_commit, str):
        raise ValueError("large-team manifest has no source commit")
    registration = protocol.registration(source_commit)
    if any(manifest.get(key) != value for key, value in registration.items()):
        raise ValueError("large-team registration differs from the approved protocol")
    if manifest.get("completion_status") not in {"incomplete", "complete"}:
        raise ValueError("invalid large-team completion status")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise ValueError("large-team file hashes must be an object")
    inputs = protocol.inputs()
    allowed = {f"input-{role}.json" for role in inputs} | {"supply-audit.json"}
    allowed |= {f"bound-{role}.json" for role in protocol.main}
    allowed |= {f"{trial_id(role, seed)}.json" for role, seed in protocol.trials()}
    _validate_artifact_files(out_dir, files, allowed)
    referenced: set[str] = set()
    for role, bundle in inputs.items():
        name = f"input-{role}.json"
        if (name in files or manifest.get("audit") is not None) and _read_registered(
            out_dir, files, name
        ) != dict(bundle):
            raise ValueError("saved large-team input differs from the registered input")
        if name in files:
            referenced.add(name)
    if manifest.get("audit") is not None:
        referenced.add("supply-audit.json")
        expected = {role: audit_input_bundle(bundle).to_dict() for role, bundle in inputs.items()}
        if _read_registered(out_dir, files, "supply-audit.json")["audits"] != expected:
            raise ValueError("large-team supply audit differs from independent recomputation")
    bounds: dict[str, Mapping[str, Any]] = {}
    for role, entry in (manifest.get("bounds") or {}).items():
        if role not in protocol.main:
            raise ValueError("large-team bound names an unregistered input")
        bound = _read_registered(out_dir, files, f"bound-{role}.json")
        referenced.add(f"bound-{role}.json")
        validate_bound(bound, protocol.main[role])
        if bound["parameters"] != _options_record(protocol.bound_options):
            raise ValueError("large-team bound parameters differ from registration")
        if entry != {"file": f"bound-{role}.json", "lb_high": lower_high(bound)}:
            raise ValueError("large-team bound row differs from its artifact")
        bounds[role] = bound
    rows = manifest.get("results")
    order = protocol.trials()
    if not isinstance(rows, list) or len(rows) > len(order):
        raise ValueError("invalid large-team result list")
    if (rows or bounds) and manifest.get("audit") is None:
        raise ValueError("large-team results require registered inputs and supply audit")
    if rows and len(bounds) != len(protocol.main):
        raise ValueError("large-team trials cannot start before every bound")
    for row, (role, seed) in zip(rows, order, strict=False):
        spec = protocol.spec(role, seed)
        if row.get("trial_id") != spec.trial_id or row.get("file") != f"{spec.trial_id}.json":
            raise ValueError("large-team order or file identity differs")
        artifact = _read_registered(out_dir, files, row["file"])
        referenced.add(row["file"])
        validate_trial(spec, artifact)
        if artifact["spec"]["source_commit"] != source_commit:
            raise ValueError("large-team trial is bound to another commit")
        lb = lower_high(bounds[role]) if role in bounds else None
        expected_row = {
            "trial_id": spec.trial_id,
            "file": row["file"],
            **trial_metrics(
                inputs[role], artifact, lb_high=lb, spread_rule_ids=sorted(protocol.spread_limits)
            ),
        }
        if row != expected_row:
            raise ValueError("large-team metric row differs from independent rescoring")
    if set(files) != referenced:
        raise ValueError("registered artifacts differ from recorded large-team progress")
    judgement = manifest.get("judgement")
    if judgement is not None and (
        len(rows) != len(order) or judgement != _judge_manifest(protocol, rows)
    ):
        raise ValueError("large-team judgement differs from recomputation")
    if manifest["completion_status"] == "complete" and (
        manifest.get("audit") is None or len(rows) != len(order) or judgement is None
    ):
        raise ValueError("large-team batch cannot be complete without every registered result")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("run", "validate"))
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--source-commit")
    args = parser.parse_args()
    if args.mode == "run":
        if not args.source_commit:
            parser.error("run requires --source-commit")
        result = run_large_team(args.out_dir, source_commit=args.source_commit)
    else:
        result = validate_large_team_directory(args.out_dir)
    print(
        json.dumps(
            {"completion_status": result["completion_status"], **(result["judgement"] or {})}
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
