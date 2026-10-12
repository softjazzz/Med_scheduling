"""Serial S18 controlled-experiment trials, manifests, and matrix admission."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from statistics import median
from typing import Any, Literal

from s18_observe import build_run_bundle, validate_run_bundle
from s18_witness import ruleset_fingerprint

from nsched_engine.problem import fingerprint, parse_problem
from nsched_engine.solve import BudgetStrategy, HintMode, Roster, SolveOptions, solve

SCREEN_REPETITIONS = 3
MATRIX_DATA_SEEDS = range(5)
MATRIX_SEARCH_SEEDS = range(5)
TRIAL_SCHEMA_VERSION = "nsched-s18-trial/v1"
EXPERIMENT_SCHEMA_VERSION = "nsched-s18-experiment/v1"
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
PUBLISHABLE_STATUSES = frozenset({"feasible", "time_limit", "optimal"})
ALL_STATUSES = PUBLISHABLE_STATUSES | {"infeasible", "unknown", "error"}
Factor = Literal["baseline", "budget", "hint", "objective", "t13"]


@dataclass(frozen=True)
class TrialSpec:
    trial_id: str
    factor: Factor
    arm_id: str
    baseline_arm_id: str
    input_bundle: Mapping[str, Any] = field(repr=False, compare=False)
    search_seed: int
    workers: int
    time_limit_s: float
    repetition: int
    budget_strategy: BudgetStrategy = "current"
    hint_mode: HintMode = "current_assignment"
    initial_hint: Roster | None = field(default=None, repr=False, compare=False)
    hint_binding: Mapping[str, Any] | None = field(default=None, repr=False, compare=False)
    optimized_rule_ids: frozenset[str] | None = None
    diagnostic_only: bool = False

    def identity(self, *, source_commit: str) -> dict[str, Any]:
        if COMMIT_RE.fullmatch(source_commit) is None:
            raise ValueError("trial source commit must be a lowercase 40-character SHA")
        payload = self.input_bundle.get("payload")
        if not isinstance(payload, Mapping):
            raise ValueError("trial input bundle has no object payload")
        parsed = parse_problem(payload)
        if parsed.problem is None:
            raise ValueError(f"trial input bundle is invalid: {parsed.issues!r}")
        problem_fingerprint = fingerprint(parsed.problem)
        if self.input_bundle.get("fingerprint") != problem_fingerprint:
            raise ValueError("trial input fingerprint does not match its payload")
        case_id = self.input_bundle.get("case_id")
        data_seed = self.input_bundle.get("data_seed")
        if not isinstance(case_id, str) or not case_id:
            raise ValueError("trial case id must be a non-empty string")
        if type(data_seed) is not int:
            raise ValueError("trial data seed must be an integer")
        if self.hint_mode == "certified_witness":
            if not isinstance(self.hint_binding, Mapping):
                raise ValueError("certified witness trial requires a hint binding")
            hint_binding: dict[str, Any] = dict(self.hint_binding)
        else:
            if self.initial_hint is not None or self.hint_binding is not None:
                raise ValueError("non-witness trial must not carry witness material")
            hint_binding = {"status": "not_applicable"}
        return {
            "trial_id": self.trial_id,
            "source_commit": source_commit,
            "factor": self.factor,
            "arm_id": self.arm_id,
            "baseline_arm_id": self.baseline_arm_id,
            "case_id": case_id,
            "problem_fingerprint": problem_fingerprint,
            "ruleset_fingerprint": ruleset_fingerprint(parsed.problem),
            "data_seed": data_seed,
            "search_seed": self.search_seed,
            "workers": self.workers,
            "time_limit_s": self.time_limit_s,
            "repetition": self.repetition,
            "budget_strategy": self.budget_strategy,
            "hint_mode": self.hint_mode,
            "hint_binding": hint_binding,
            "optimized_rule_ids": (
                None if self.optimized_rule_ids is None else sorted(self.optimized_rule_ids)
            ),
            "diagnostic_only": self.diagnostic_only,
        }


def run_trial(spec: TrialSpec, *, source_commit: str) -> dict[str, Any]:
    """Run one declared trial synchronously and validate the artifact before returning."""
    identity = spec.identity(source_commit=source_commit)
    parsed = parse_problem(spec.input_bundle["payload"])
    if parsed.problem is None:  # guarded by identity; narrows the type
        raise ValueError(f"trial input bundle is invalid: {parsed.issues!r}")
    options = SolveOptions(
        time_limit_s=spec.time_limit_s,
        workers=spec.workers,
        seed=spec.search_seed,
        diagnose=False,
        capture_trace=True,
        budget_strategy=spec.budget_strategy,
        hint_mode=spec.hint_mode,
        initial_hint=spec.initial_hint,
        optimized_rule_ids=spec.optimized_rule_ids,
    )
    result = solve(parsed.problem, options)
    artifact: dict[str, Any] = {
        "schema_version": TRIAL_SCHEMA_VERSION,
        "spec": identity,
        "status": result.status,
        "publishable": result.publishable,
    }
    if result.publishable:
        artifact["run_bundle"] = build_run_bundle(
            spec.input_bundle,
            result,
            options,
            source_commit=source_commit,
            compact_rosters=True,
        )
    else:
        artifact["telemetry"] = {
            "engine_stats": dict(result.stats),
            "solver_calls": (
                [] if result.trace is None else [asdict(item) for item in result.trace.solver_calls]
            ),
            "message": result.message,
            "summary": result.message,
        }
    validate_trial(spec, artifact)
    return artifact


def validate_trial(spec: TrialSpec, artifact: Mapping[str, Any]) -> None:
    """Reject a trial that loses its controls or confuses publishability states."""
    if artifact.get("schema_version") != TRIAL_SCHEMA_VERSION:
        raise ValueError("unsupported S18 trial schema version")
    identity = artifact.get("spec")
    if not isinstance(identity, Mapping):
        raise ValueError("trial artifact has no spec identity")
    source_commit = identity.get("source_commit")
    if not isinstance(source_commit, str) or dict(identity) != spec.identity(
        source_commit=source_commit
    ):
        raise ValueError("trial artifact spec identity does not match its declaration")
    status = artifact.get("status")
    if status not in ALL_STATUSES:
        raise ValueError("trial status is invalid")
    publishable = artifact.get("publishable")
    if publishable != (status in PUBLISHABLE_STATUSES):
        raise ValueError("trial status and publishability disagree")
    if publishable:
        run_bundle = artifact.get("run_bundle")
        if not isinstance(run_bundle, Mapping):
            raise ValueError("publishable trial has no run bundle")
        if run_bundle.get("run", {}).get("status") != status:
            raise ValueError("trial status differs from its run bundle")
        validate_run_bundle(spec.input_bundle, run_bundle)
        run_identity = run_bundle.get("input")
        run_controls = run_bundle.get("run")
        if not isinstance(run_identity, Mapping) or not isinstance(run_controls, Mapping):
            raise ValueError("publishable trial run has no identity or controls")
        expected_controls = {
            "source_commit": identity["source_commit"],
            "search_seed": identity["search_seed"],
            "workers": identity["workers"],
            "time_limit_s": identity["time_limit_s"],
            "budget_strategy": identity["budget_strategy"],
            "hint_mode": identity["hint_mode"],
            "optimized_rule_ids": identity["optimized_rule_ids"],
        }
        if any(run_controls.get(key) != value for key, value in expected_controls.items()):
            raise ValueError("trial controls differ from the validated run bundle")
        expected_input = {
            "case_id": identity["case_id"],
            "data_seed": identity["data_seed"],
            "problem_fingerprint": identity["problem_fingerprint"],
            "ruleset_fingerprint": identity["ruleset_fingerprint"],
        }
        if any(run_identity.get(key) != value for key, value in expected_input.items()):
            raise ValueError("trial input controls differ from the validated run bundle")
        if "telemetry" in artifact:
            raise ValueError("publishable trial must not duplicate nonpublishable telemetry")
        return
    if any(key in artifact for key in ("run_bundle", "quality", "roster")):
        raise ValueError("nonpublishable trial must not claim roster quality")
    telemetry = artifact.get("telemetry")
    if not isinstance(telemetry, Mapping):
        raise ValueError("nonpublishable trial has no telemetry")
    if not isinstance(telemetry.get("engine_stats"), Mapping):
        raise ValueError("nonpublishable trial has no engine stats")
    if not isinstance(telemetry.get("solver_calls"), list):
        raise ValueError("nonpublishable trial has no solver calls")
    if not isinstance(telemetry.get("message"), str) or not telemetry.get("message"):
        raise ValueError("nonpublishable trial has no message")
    if not isinstance(telemetry.get("summary"), str) or not telemetry.get("summary"):
        raise ValueError("nonpublishable trial has no status summary")


def _changed_factor_controls(baseline: Mapping[str, Any], arm: Mapping[str, Any]) -> frozenset[str]:
    controls = (
        "case_id",
        "problem_fingerprint",
        "ruleset_fingerprint",
        "data_seed",
        "search_seed",
        "workers",
        "time_limit_s",
        "repetition",
        "budget_strategy",
        "hint_mode",
        "hint_binding",
        "optimized_rule_ids",
    )
    return frozenset(key for key in controls if baseline.get(key) != arm.get(key))


def _trial_metrics(artifact: Mapping[str, Any]) -> dict[str, Any] | None:
    if artifact.get("publishable") is not True:
        return None
    run_bundle = artifact["run_bundle"]
    vector = run_bundle["final_quality"]["soft_consistency"]["objective_vector"]
    high_stage = next(
        (stage for stage in run_bundle["stage_quality"] if stage["tier"] == "high"),
        None,
    )
    high_gap = None
    if high_stage is not None:
        objective = high_stage.get("solver_objective_at_stage_end")
        bound = high_stage.get("best_objective_bound")
        if isinstance(objective, int) and isinstance(bound, int):
            high_gap = objective - bound
    return {
        "objective_vector": dict(vector),
        "high_gap": high_gap,
        "first_feasible_time_s": run_bundle["solver_calls"][0]["first_solution_wall_time_s"],
    }


def build_experiment_manifest(
    specs: Sequence[TrialSpec], artifact_paths: Sequence[Path]
) -> dict[str, Any]:
    """Bind declared trials to validated files and enforce one changed factor per arm."""
    if len(specs) != len(artifact_paths):
        raise ValueError("trial specs and artifact paths have different lengths")
    artifacts: list[Mapping[str, Any]] = []
    for spec, path in zip(specs, artifact_paths, strict=True):
        raw = path.read_bytes()
        artifact = json.loads(raw)
        if not isinstance(artifact, Mapping):
            raise ValueError("trial artifact file must contain an object")
        validate_trial(spec, artifact)
        artifacts.append(artifact)

    baseline_by_repetition = {
        spec.repetition: artifact["spec"]
        for spec, artifact in zip(specs, artifacts, strict=True)
        if spec.factor == "baseline" and spec.arm_id == spec.baseline_arm_id
    }
    allowed_changes = {
        "budget": frozenset({"budget_strategy"}),
        "hint": frozenset({"hint_mode", "hint_binding"}),
        "objective": frozenset({"optimized_rule_ids"}),
        "t13": frozenset({"case_id", "problem_fingerprint", "ruleset_fingerprint"}),
    }
    for spec, artifact in zip(specs, artifacts, strict=True):
        if spec.factor == "baseline":
            continue
        baseline = baseline_by_repetition.get(spec.repetition)
        if baseline is None:
            raise ValueError("experiment arm has no matching baseline repetition")
        changed = _changed_factor_controls(baseline, artifact["spec"])
        allowed = allowed_changes.get(spec.factor, frozenset())
        if not changed or not changed <= allowed:
            raise ValueError("experiment arm changes more than its declared factor")
        if spec.factor in {"objective", "t13"} and not spec.diagnostic_only:
            raise ValueError("objective and T13 arms must be diagnostic only")

    rows = []
    for spec, artifact, path in zip(specs, artifacts, artifact_paths, strict=True):
        identity = artifact["spec"]
        rows.append(
            {
                **dict(identity),
                "artifact_path": path.as_posix(),
                "artifact_sha256": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest(),
                "status": artifact["status"],
                "publishable": artifact["publishable"],
                "diagnostic_only": spec.diagnostic_only,
                "metrics": _trial_metrics(artifact),
            }
        )
    rows.sort(key=lambda item: (item["factor"], item["arm_id"], item["repetition"]))
    return {"schema_version": EXPERIMENT_SCHEMA_VERSION, "trials": rows}


def _median_metrics(rows: list[Mapping[str, Any]]) -> dict[str, Any]:
    vectors = [row["metrics"]["objective_vector"] for row in rows]
    raw_gaps = [row["metrics"].get("high_gap") for row in rows]
    high_gap = (
        median(float(value) for value in raw_gaps)
        if all(isinstance(value, int | float) for value in raw_gaps)
        else float("inf")
    )
    return {
        "objective_vector": {
            tier: median(float(vector[tier]) for vector in vectors)
            for tier in ("high", "normal", "low")
        },
        "high_gap": high_gap,
        "first_feasible_time_s": median(
            float(row["metrics"]["first_feasible_time_s"]) for row in rows
        ),
    }


def select_for_matrix(manifest: Mapping[str, Any]) -> tuple[str, ...]:
    """Apply the pre-registered 3/3, quality, and improvement admission gate."""
    if manifest.get("schema_version") != EXPERIMENT_SCHEMA_VERSION:
        raise ValueError("unsupported S18 experiment manifest schema version")
    raw_trials = manifest.get("trials")
    if not isinstance(raw_trials, list) or not all(
        isinstance(item, Mapping) for item in raw_trials
    ):
        raise ValueError("experiment manifest trials must be a list of objects")
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in raw_trials:
        arm_id = row.get("arm_id")
        if isinstance(arm_id, str):
            grouped[arm_id].append(row)
    baseline_rows = grouped.get("baseline", [])
    if {row.get("repetition") for row in baseline_rows} != set(range(SCREEN_REPETITIONS)):
        raise ValueError("experiment manifest has no complete baseline repetitions")
    if not all(row.get("publishable") is True for row in baseline_rows):
        return ()
    baseline = _median_metrics(baseline_rows)

    eligible: list[tuple[float, float, float, str]] = []
    for arm_id, rows in grouped.items():
        if arm_id == "baseline":
            continue
        if {row.get("repetition") for row in rows} != set(range(SCREEN_REPETITIONS)):
            continue
        if not all(row.get("publishable") is True for row in rows):
            continue
        if any(
            row.get("diagnostic_only") is True or row.get("factor") in {"objective", "t13"}
            for row in rows
        ):
            continue
        candidate = _median_metrics(rows)
        baseline_vector = baseline["objective_vector"]
        candidate_vector = candidate["objective_vector"]
        if any(candidate_vector[tier] > baseline_vector[tier] for tier in baseline_vector):
            continue
        improves_high = candidate_vector["high"] < baseline_vector["high"]
        improves_gap = candidate["high_gap"] < baseline["high_gap"]
        improves_first = (
            candidate["first_feasible_time_s"] <= baseline["first_feasible_time_s"] * 0.8
        )
        if not (improves_high or improves_gap or improves_first):
            continue
        eligible.append(
            (
                candidate_vector["high"],
                candidate["high_gap"],
                candidate["first_feasible_time_s"],
                arm_id,
            )
        )
    eligible.sort()
    return tuple(item[-1] for item in eligible[:2])
