"""Serial S18 controlled-experiment trials, manifests, and matrix admission."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from statistics import median
from typing import Any, Literal, cast

from s18_cases import ci_pressure_input_bundle, ci_pressure_witness_bundle
from s18_observe import (
    HINT_RUN_SCHEMA_VERSION,
    OBJECTIVE_OBSERVATION_SCHEMA_VERSION,
    build_run_bundle,
    objective_observation_records,
    validate_feasibility_budget,
    validate_hint_observations,
    validate_objective_observations,
    validate_run_bundle,
)
from s18_variants import VariantName, variant_input_bundle
from s18_witness import certify_witness, ruleset_fingerprint

from nsched_engine.compile import ModelBuilder
from nsched_engine.problem import fingerprint, parse_problem
from nsched_engine.solve import (
    BudgetStrategy,
    FeasibilityBudget,
    HintMode,
    Roster,
    SolveOptions,
    solve,
)

SCREEN_REPETITIONS = 3
MATRIX_DATA_SEEDS = range(5)
MATRIX_SEARCH_SEEDS = range(5)
TRIAL_SCHEMA_VERSION = "nsched-s18-trial/v2"
LEGACY_TRIAL_SCHEMA_VERSION = "nsched-s18-trial/v1"
EXPERIMENT_SCHEMA_VERSION = "nsched-s18-experiment/v1"
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
PUBLISHABLE_STATUSES = frozenset({"feasible", "time_limit", "optimal"})
ALL_STATUSES = PUBLISHABLE_STATUSES | {"infeasible", "unknown", "error"}
Factor = Literal["baseline", "budget", "hint", "objective", "t13"]
FULL_HINT_ARMS: tuple[tuple[str, HintMode], ...] = (
    ("baseline", "current_assignment"),
    ("hint-full", "current_solution"),
)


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
    hint_preparation_s: float | None = field(default=None, repr=False, compare=False)
    required_objective_observation_schema_version: str | None = None
    feasibility_budget: FeasibilityBudget | None = None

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
        identity = {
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
        if self.required_objective_observation_schema_version is not None:
            if (
                self.required_objective_observation_schema_version
                != OBJECTIVE_OBSERVATION_SCHEMA_VERSION
            ):
                raise ValueError("trial requires an unsupported objective observation schema")
            identity["required_objective_observation_schema_version"] = (
                self.required_objective_observation_schema_version
            )
        if self.feasibility_budget is not None:
            if self.feasibility_budget not in ("tier_share", "remaining"):
                raise ValueError("invalid feasibility budget")
            identity["feasibility_budget"] = self.feasibility_budget
        return identity


def _soft_ids_by_template(input_bundle: Mapping[str, Any], template: str) -> frozenset[str]:
    payload = input_bundle.get("payload")
    if not isinstance(payload, Mapping):
        raise ValueError("experiment input bundle has no object payload")
    parsed = parse_problem(payload)
    if parsed.problem is None:
        raise ValueError(f"experiment input bundle is invalid: {parsed.issues!r}")
    return frozenset(
        rule.id
        for rule in parsed.problem.rules
        if rule.priority != "hard" and rule.template == template
    )


def ci_mechanism_specs() -> tuple[TrialSpec, ...]:
    """Declare the eight 30-person mechanism arms, including a certified witness."""
    input_bundle = ci_pressure_input_bundle()
    preparation_started = time.perf_counter()
    certificate = certify_witness(input_bundle, ci_pressure_witness_bundle())
    hint_preparation_s = time.perf_counter() - preparation_started
    witness_binding = {
        "case_id": certificate.case_id,
        "problem_fingerprint": certificate.problem_fingerprint,
        "ruleset_fingerprint": certificate.ruleset_fingerprint,
        "witness_version": certificate.witness_version,
    }
    workload_ids = _soft_ids_by_template(input_bundle, "T09")
    fairness_ids = _soft_ids_by_template(input_bundle, "T10")
    common: dict[str, Any] = {
        "input_bundle": input_bundle,
        "search_seed": 0,
        "workers": 1,
        "time_limit_s": 10.0,
        "repetition": 0,
    }
    return (
        TrialSpec(
            trial_id="ci-budget-current",
            factor="budget",
            arm_id="budget-current",
            baseline_arm_id="budget-current",
            **common,
        ),
        TrialSpec(
            trial_id="ci-budget-high-first",
            factor="budget",
            arm_id="budget-high-first",
            baseline_arm_id="budget-current",
            budget_strategy="high_first",
            **common,
        ),
        TrialSpec(
            trial_id="ci-hint-none",
            factor="hint",
            arm_id="hint-none",
            baseline_arm_id="hint-current-assignment",
            hint_mode="none",
            **common,
        ),
        TrialSpec(
            trial_id="ci-hint-current-assignment",
            factor="hint",
            arm_id="hint-current-assignment",
            baseline_arm_id="hint-current-assignment",
            **common,
        ),
        TrialSpec(
            trial_id="ci-hint-certified-witness",
            factor="hint",
            arm_id="hint-certified-witness",
            baseline_arm_id="hint-current-assignment",
            hint_mode="certified_witness",
            initial_hint=certificate.roster,
            hint_binding=witness_binding,
            hint_preparation_s=hint_preparation_s,
            **common,
        ),
        TrialSpec(
            trial_id="ci-objective-full",
            factor="objective",
            arm_id="objective-full",
            baseline_arm_id="objective-full",
            **common,
        ),
        TrialSpec(
            trial_id="ci-objective-workload",
            factor="objective",
            arm_id="objective-workload",
            baseline_arm_id="objective-full",
            optimized_rule_ids=workload_ids,
            diagnostic_only=True,
            **common,
        ),
        TrialSpec(
            trial_id="ci-objective-fairness",
            factor="objective",
            arm_id="objective-fairness",
            baseline_arm_id="objective-full",
            optimized_rule_ids=fairness_ids,
            diagnostic_only=True,
            **common,
        ),
    )


def screening_specs(
    base_input: Mapping[str, Any], variants: Mapping[str, Mapping[str, Any]]
) -> tuple[TrialSpec, ...]:
    """Declare the 24 serial 200-person screening trials in stable order."""
    if set(variants) != {"monthly", "rolling", "combined"}:
        raise ValueError("screening requires monthly, rolling, and combined T13 variants")
    for name, variant in variants.items():
        _validate_t13_variant(base_input, variant, name)
    workload_ids = _soft_ids_by_template(base_input, "T09")
    fairness_ids = _soft_ids_by_template(base_input, "T10")
    arms: tuple[dict[str, Any], ...] = (
        {"arm_id": "baseline", "factor": "baseline", "input_bundle": base_input},
        {
            "arm_id": "budget-high-first",
            "factor": "budget",
            "input_bundle": base_input,
            "budget_strategy": "high_first",
        },
        {
            "arm_id": "hint-none",
            "factor": "hint",
            "input_bundle": base_input,
            "hint_mode": "none",
        },
        {
            "arm_id": "objective-workload",
            "factor": "objective",
            "input_bundle": base_input,
            "optimized_rule_ids": workload_ids,
            "diagnostic_only": True,
        },
        {
            "arm_id": "objective-fairness",
            "factor": "objective",
            "input_bundle": base_input,
            "optimized_rule_ids": fairness_ids,
            "diagnostic_only": True,
        },
        *(
            {
                "arm_id": f"t13-{name}",
                "factor": "t13",
                "input_bundle": variants[name],
                "diagnostic_only": True,
            }
            for name in ("monthly", "rolling", "combined")
        ),
    )
    specs: list[TrialSpec] = []
    for arm in arms:
        for repetition in range(SCREEN_REPETITIONS):
            arm_id = str(arm["arm_id"])
            specs.append(
                TrialSpec(
                    trial_id=f"{arm_id}-r{repetition}",
                    factor=arm["factor"],
                    arm_id=arm_id,
                    baseline_arm_id="baseline",
                    input_bundle=arm["input_bundle"],
                    search_seed=0,
                    workers=8,
                    time_limit_s=60.0,
                    repetition=repetition,
                    budget_strategy=arm.get("budget_strategy", "current"),
                    hint_mode=arm.get("hint_mode", "current_assignment"),
                    optimized_rule_ids=arm.get("optimized_rule_ids"),
                    diagnostic_only=bool(arm.get("diagnostic_only", False)),
                )
            )
    return tuple(specs)


def full_hint_specs(base_input: Mapping[str, Any]) -> tuple[TrialSpec, ...]:
    """Separate preregistered comparison; the original 24 trials remain unchanged."""
    frozen_path = Path(__file__).resolve().parents[2] / "docs/results/s18-pressure-200-seed-0.json"
    frozen = _read_json_object(frozen_path)
    if any(
        base_input.get(key) != frozen[key]
        for key in (
            "schema_version",
            "case_id",
            "data_seed",
            "fingerprint",
            "payload",
        )
    ):
        raise ValueError("registered full hint input must be the frozen 200-person seed-zero case")
    return tuple(
        TrialSpec(
            trial_id=f"{arm}-r{repetition}",
            factor="baseline" if arm == "baseline" else "hint",
            arm_id=arm,
            baseline_arm_id="baseline",
            input_bundle=base_input,
            search_seed=0,
            workers=8,
            time_limit_s=60.0,
            repetition=repetition,
            hint_mode=mode,
        )
        for arm, mode in FULL_HINT_ARMS
        for repetition in range(SCREEN_REPETITIONS)
    )


def full_hint_ci_specs() -> tuple[TrialSpec, ...]:
    base = ci_pressure_input_bundle()
    return tuple(
        TrialSpec(
            trial_id=f"ci-{arm}",
            factor="baseline" if arm == "baseline" else "hint",
            arm_id=arm,
            baseline_arm_id="baseline",
            input_bundle=base,
            search_seed=0,
            workers=1,
            time_limit_s=10.0,
            repetition=0,
            hint_mode=mode,
        )
        for arm, mode in FULL_HINT_ARMS
    )


def run_full_hint_ci(*, source_commit: str) -> dict[str, Any]:
    trials = []
    for spec in full_hint_ci_specs():
        artifact = run_trial(spec, source_commit=source_commit)
        if artifact["publishable"] is not True:
            raise ValueError(f"full hint CI arm {spec.arm_id} did not publish a roster")
        trials.append({"arm_id": spec.arm_id, "artifact": artifact})
    return {
        "schema_version": "nsched-s18-full-hint-ci/v1",
        "source_commit": source_commit,
        "trials": trials,
    }


def run_full_hint_screening(
    specs: Sequence[TrialSpec],
    *,
    source_commit: str,
    out_dir: Path,
    manifest_path: Path,
) -> dict[str, Any]:
    """Reject any unregistered factor before solving or creating output files."""
    if len(specs) != 2 * SCREEN_REPETITIONS:
        raise ValueError("full hint screening requires exactly six trials")
    registered = full_hint_specs(specs[0].input_bundle)
    if [spec.identity(source_commit=source_commit) for spec in specs] != [
        spec.identity(source_commit=source_commit) for spec in registered
    ]:
        raise ValueError("full hint controls or order differ from registration")
    paths = []
    for position, spec in enumerate(specs, start=1):
        path = out_dir / f"{spec.trial_id}.json"
        artifact = write_trial_artifact(
            spec,
            path,
            source_commit=source_commit,
            required_schema_version=TRIAL_SCHEMA_VERSION,
        )
        paths.append(path)
        print(
            f"[{position}/{len(specs)}] {spec.trial_id}: {artifact['status']}",
            flush=True,
        )
    manifest = build_experiment_manifest(specs, paths)
    manifest["registration"] = "nsched-s18-full-hint-screening/v1"
    manifest["summary"] = _screening_summary(manifest)
    manifest["selected_for_matrix"] = list(select_for_matrix(manifest))
    _write_bound_json(manifest_path, manifest)
    return manifest


def run_ci_mechanism(*, source_commit: str) -> dict[str, Any]:
    """Run all eight 30-person mechanism arms serially and return one bound bundle."""
    specs = ci_mechanism_specs()
    trials = []
    for spec in specs:
        artifact = run_trial(spec, source_commit=source_commit)
        if artifact["publishable"] is not True:
            raise ValueError(f"CI mechanism arm {spec.arm_id} did not publish a roster")
        trials.append({"arm_id": spec.arm_id, "artifact": artifact})
    input_identity = specs[0].identity(source_commit=source_commit)
    return {
        "schema_version": "nsched-s18-ci-mechanism/v1",
        "source_commit": source_commit,
        "input": {
            "case_id": input_identity["case_id"],
            "data_seed": input_identity["data_seed"],
            "problem_fingerprint": input_identity["problem_fingerprint"],
            "ruleset_fingerprint": input_identity["ruleset_fingerprint"],
        },
        "trials": trials,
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
        feasibility_budget=spec.feasibility_budget or "tier_share",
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
        "preparation": {
            "schema_version": "nsched-s18-preparation/v1",
            "hint_construction_and_certification_s": (
                spec.hint_preparation_s if spec.hint_mode == "certified_witness" else 0.0
            ),
            "inside_solve_budget": False,
        },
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
            "feasibility_budget": options.feasibility_budget,
            "objective_observation_schema_version": OBJECTIVE_OBSERVATION_SCHEMA_VERSION,
            "engine_stats": dict(result.stats),
            "solver_calls": objective_observation_records(
                [] if result.trace is None else [asdict(item) for item in result.trace.solver_calls]
            ),
            "message": result.message,
            "summary": result.message,
        }
    validate_trial(spec, artifact)
    return artifact


def validate_trial(spec: TrialSpec, artifact: Mapping[str, Any]) -> None:
    """Reject a trial that loses its controls or confuses publishability states."""
    if artifact.get("schema_version") not in {
        TRIAL_SCHEMA_VERSION,
        LEGACY_TRIAL_SCHEMA_VERSION,
    }:
        raise ValueError("unsupported S18 trial schema version")
    hint_evidence_required = artifact.get("schema_version") == TRIAL_SCHEMA_VERSION
    if not hint_evidence_required and spec.hint_mode == "current_solution":
        raise ValueError("full solution hint requires trial schema v2")
    identity = artifact.get("spec")
    if not isinstance(identity, Mapping):
        raise ValueError("trial artifact has no spec identity")
    source_commit = identity.get("source_commit")
    if not isinstance(source_commit, str) or dict(identity) != spec.identity(
        source_commit=source_commit
    ):
        raise ValueError("trial artifact spec identity does not match its declaration")
    if "preparation" in artifact:
        preparation = artifact["preparation"]
        if (
            not isinstance(preparation, Mapping)
            or preparation.get("schema_version") != "nsched-s18-preparation/v1"
        ):
            raise ValueError("trial preparation schema is invalid")
        seconds = preparation.get("hint_construction_and_certification_s")
        if (
            isinstance(seconds, bool)
            or not isinstance(seconds, int | float)
            or not math.isfinite(seconds)
            or seconds < 0
        ):
            raise ValueError("trial hint preparation time is invalid")
        if preparation.get("inside_solve_budget") is not False:
            raise ValueError("trial preparation must be reported outside solve budget")
        if spec.hint_mode != "certified_witness" and seconds != 0:
            raise ValueError("trial without witness has unexpected preparation cost")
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
        if hint_evidence_required and run_bundle.get("schema_version") != HINT_RUN_SCHEMA_VERSION:
            raise ValueError("new trial hint evidence requires run schema v3")
        if run_bundle.get("run", {}).get("status") != status:
            raise ValueError("trial status differs from its run bundle")
        budget_control = run_bundle.get("run", {})
        if budget_control.get("feasibility_budget", "tier_share") != (
            spec.feasibility_budget or "tier_share"
        ) or (spec.feasibility_budget is not None and "feasibility_budget" not in budget_control):
            raise ValueError("trial feasibility budget differs from registration")
        required_objectives = spec.required_objective_observation_schema_version
        if (
            required_objectives is not None
            and run_bundle.get("run", {}).get("objective_observation_schema_version")
            != required_objectives
        ):
            raise ValueError("trial run lacks its required objective observation schema")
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
    if telemetry.get("feasibility_budget", "tier_share") != (
        spec.feasibility_budget or "tier_share"
    ) or (spec.feasibility_budget is not None and "feasibility_budget" not in telemetry):
        raise ValueError("failure feasibility budget differs from registration")
    if not isinstance(telemetry.get("engine_stats"), Mapping):
        raise ValueError("nonpublishable trial has no engine stats")
    if not isinstance(telemetry.get("solver_calls"), list):
        raise ValueError("nonpublishable trial has no solver calls")
    if not isinstance(telemetry.get("message"), str) or not telemetry.get("message"):
        raise ValueError("nonpublishable trial has no message")
    if not isinstance(telemetry.get("summary"), str) or not telemetry.get("summary"):
        raise ValueError("nonpublishable trial has no status summary")
    _validate_failure_telemetry(
        spec, status, telemetry, hint_evidence_required=hint_evidence_required
    )


def _validate_failure_telemetry(
    spec: TrialSpec,
    status: str,
    telemetry: Mapping[str, Any],
    *,
    hint_evidence_required: bool,
) -> None:
    stats = telemetry["engine_stats"]
    parsed = parse_problem(spec.input_bundle["payload"])
    assert parsed.problem is not None
    ids = spec.optimized_rule_ids
    if ids is None:
        ids = frozenset(rule.id for rule in parsed.problem.rules if rule.priority != "hard")
    expected = {
        "stats_schema_version": "nsched-solve-stats/v3",
        "search_seed": spec.search_seed,
        "seed": spec.search_seed,
        "workers": spec.workers,
        "time_limit_s": spec.time_limit_s,
        "budget_strategy": spec.budget_strategy,
        "hint_mode": spec.hint_mode,
        "objective_scope": "all" if spec.optimized_rule_ids is None else "selected",
        "optimized_rule_count": len(ids),
        "optimized_rule_ids_sha256": "sha256:"
        + hashlib.sha256("\n".join(sorted(ids)).encode()).hexdigest(),
        "solver_wall_time_scope": "main_schedule_solves",
        "diagnosis_solver_calls": 0,
        "diagnosis_solver_wall_time_s": 0.0,
    }
    if any(stats.get(key) != value for key, value in expected.items()):
        raise ValueError("nonpublishable trial controls differ from engine telemetry")
    for key in (
        "build_time_s",
        "check_time_s",
        "engine_wall_time_s",
        "solver_wall_time_s",
        "wall_time_s",
    ):
        value = stats.get(key)
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or not math.isfinite(value)
            or value < 0
        ):
            raise ValueError("nonpublishable timing telemetry is invalid")
    for key in (
        "assignment_variables",
        "model_variables_total",
        "model_constraints_total",
        "num_variables",
        "num_constraints",
    ):
        if type(stats.get(key)) is not int or stats[key] < 0:
            raise ValueError("nonpublishable model stats are invalid")
    for alias, key in (
        ("wall_time_s", "engine_wall_time_s"),
        ("num_variables", "model_variables_total"),
        ("num_constraints", "model_constraints_total"),
    ):
        if stats[alias] != stats[key]:
            raise ValueError("nonpublishable legacy stats differ from current telemetry")
    calls = telemetry["solver_calls"]
    if not calls or not all(isinstance(call, Mapping) for call in calls):
        raise ValueError("nonpublishable trial status requires solver call telemetry")
    if "feasibility_budget" in telemetry or "feasibility_budget_mode" in stats:
        budget_builder = ModelBuilder(parsed.problem).build()
        budget_tiers = [
            tier
            for tier in ("high", "normal", "low")
            if budget_builder.tier_objective(tier, ids) is not None
        ]
        validate_feasibility_budget(telemetry, stats, calls, budget_tiers)
    objective_version = telemetry.get("objective_observation_schema_version")
    required_objectives = spec.required_objective_observation_schema_version
    if required_objectives is not None and objective_version != required_objectives:
        raise ValueError("nonpublishable trial lacks its required objective observation schema")
    if objective_version is None:
        if any(
            field in call
            for call in calls
            for field in (
                "solution_objective",
                "solution_info",
                "response_objective_status",
            )
        ):
            raise ValueError("v2 failure objective observations require a schema version")
    else:
        validate_objective_observations(
            {"objective_observation_schema_version": objective_version}, calls
        )
    if hint_evidence_required:
        builder = ModelBuilder(parsed.problem).build()
        validate_hint_observations(
            calls,
            spec.hint_mode,
            assignment_variables=len(builder.x),
            model_variables_total=len(builder.model.proto.variables),
            required=True,
        )
    first, last = calls[0], calls[-1]
    if first.get("phase") != "feasibility" or first.get("tier") is not None:
        raise ValueError("nonpublishable trial status has no feasibility call")
    if stats.get("feasibility_cp_sat_status") != first.get("cp_sat_status") or stats.get(
        "cp_sat_status"
    ) != last.get("cp_sat_status"):
        raise ValueError("nonpublishable status differs from solver calls")
    status_outcomes = {
        "UNKNOWN": "no_solution_or_proof",
        "INFEASIBLE": "proven_infeasible",
        "OPTIMAL": "proven_optimal",
        "FEASIBLE": "feasible_not_proven",
        "MODEL_INVALID": "solver_error",
    }
    for position, call in enumerate(calls):
        if call.get("cp_sat_status") not in status_outcomes or call.get(
            "outcome"
        ) != status_outcomes.get(call.get("cp_sat_status")):
            raise ValueError("nonpublishable solver status/outcome disagree")
        hint = "none"
        if position == 0 and spec.hint_mode == "certified_witness":
            hint = "certified_witness"
        elif position > 0 and spec.hint_mode != "none":
            hint = (
                "current_solution" if spec.hint_mode == "current_solution" else "current_assignment"
            )
        if call.get("hint_source") != hint:
            raise ValueError("nonpublishable hint controls differ from solver calls")
        if call.get("response_size_phase") != "solver_response_after_presolve":
            raise ValueError("nonpublishable solver response phase is invalid")
        for key in (
            "response_num_integers",
            "response_num_booleans",
            "response_num_fixed_booleans",
            "num_conflicts",
            "num_branches",
            "num_binary_propagations",
            "num_integer_propagations",
            "num_restarts",
            "num_lp_iterations",
        ):
            if type(call.get(key)) is not int or call[key] < 0:
                raise ValueError("nonpublishable solver count telemetry is invalid")
        for key in ("budget_s", "wall_time_s", "deterministic_time_s"):
            value = call.get(key)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError("nonpublishable solver timing telemetry is invalid")
        if call["budget_s"] > spec.time_limit_s:
            raise ValueError("nonpublishable solver budget exceeds declared control")
    if status in {"unknown", "infeasible"} and (
        len(calls) != 1 or first.get("cp_sat_status") != status.upper()
    ):
        raise ValueError("nonpublishable trial status contradicts its solver evidence")
    if status in {"unknown", "infeasible"} and any(
        first.get(key) is not None for key in ("objective", "bound", "first_solution_wall_time_s")
    ):
        raise ValueError("nonpublishable solver call cannot claim a solution or quality")
    if status == "error" and not (
        last.get("cp_sat_status") == "MODEL_INVALID"
        or (len(calls) > 1 and last.get("cp_sat_status") == "INFEASIBLE")
        or (
            first.get("cp_sat_status") in {"OPTIMAL", "FEASIBLE"}
            and telemetry["message"].startswith("internal error:")
        )
    ):
        raise ValueError("error status requires solver or internal validation failure evidence")
    wall = sum(call["wall_time_s"] for call in calls)
    if not math.isclose(stats.get("solver_wall_time_s", -1), wall, abs_tol=1e-9):
        raise ValueError("nonpublishable solver wall telemetry differs from calls")


def write_trial_artifact(
    spec: TrialSpec,
    path: Path,
    *,
    source_commit: str,
    required_schema_version: str | None = None,
) -> dict[str, Any]:
    """Write one validated trial atomically, or safely reuse the exact existing trial."""
    if path.exists():
        existing = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(existing, Mapping):
            raise ValueError("existing trial artifact must contain an object")
        if (
            required_schema_version is not None
            and existing.get("schema_version") != required_schema_version
        ):
            raise ValueError("existing trial schema lacks required hint evidence")
        validate_trial(spec, existing)
        if existing["spec"]["source_commit"] != source_commit:
            raise ValueError("existing trial artifact source commit differs")
        return dict(existing)

    artifact = run_trial(spec, source_commit=source_commit)
    if (
        required_schema_version is not None
        and artifact.get("schema_version") != required_schema_version
    ):
        raise ValueError("new trial schema lacks required hint evidence")
    validate_trial(spec, artifact)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(artifact, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    temporary.replace(path)
    return artifact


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


def _validate_t13_variant(base: Mapping[str, Any], variant: Mapping[str, Any], name: str) -> None:
    if name not in {"monthly", "rolling", "combined"}:
        raise ValueError("unregistered T13 variant")
    expected = variant_input_bundle(base, cast(VariantName, name))
    if any(
        variant.get(key) != expected[key]
        for key in ("payload", "case_id", "fingerprint", "variant")
    ):
        raise ValueError("T13 variant changes more than its registered declaration")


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
    final_quality = run_bundle["final_quality"]
    engine_stats = run_bundle["engine_stats"]
    return {
        "objective_vector": dict(vector),
        "high_gap": high_gap,
        "first_feasible_time_s": run_bundle["solver_calls"][0]["first_solution_wall_time_s"],
        "tier_results": [
            {
                "tier": stage["tier"],
                "objective": stage["solver_objective_at_stage_end"],
                "bound": stage["best_objective_bound"],
                "optimal": stage["optimal"],
            }
            for stage in run_bundle["stage_quality"]
        ],
        "workload_gap_to_lower_bound_minutes": {
            rule_id: detail["gap_to_lower_bound_minutes"]
            for rule_id, detail in final_quality["workload"].items()
        },
        "fairness_actual_spread": {
            rule_id: detail["actual_spread"]
            for rule_id, detail in final_quality["fairness"].items()
        },
        "model": {
            "variables": engine_stats["model_variables_total"],
            "constraints": engine_stats["model_constraints_total"],
        },
        "timing_s": {
            "build": engine_stats["build_time_s"],
            "solver": engine_stats["solver_wall_time_s"],
            "check": engine_stats["check_time_s"],
            "engine": engine_stats["engine_wall_time_s"],
        },
    }


def build_experiment_manifest(
    specs: Sequence[TrialSpec], artifact_paths: Sequence[Path]
) -> dict[str, Any]:
    """Bind declared trials to validated files and enforce one changed factor per arm."""
    if len(specs) != len(artifact_paths):
        raise ValueError("trial specs and artifact paths have different lengths")
    for keys in (
        [spec.trial_id for spec in specs],
        [(spec.arm_id, spec.repetition) for spec in specs],
        [path.resolve() for path in artifact_paths],
    ):
        if len(set(keys)) != len(keys):
            raise ValueError("duplicate experiment trial, arm repetition, or artifact path")
    artifacts: list[Mapping[str, Any]] = []
    for spec, path in zip(specs, artifact_paths, strict=True):
        raw = path.read_bytes()
        artifact = json.loads(raw)
        if not isinstance(artifact, Mapping):
            raise ValueError("trial artifact file must contain an object")
        validate_trial(spec, artifact)
        artifacts.append(artifact)

    commits = {artifact["spec"]["source_commit"] for artifact in artifacts}
    versions = {
        artifact.get("run_bundle", artifact.get("telemetry", {}))["engine_stats"].get(
            "ortools_version"
        )
        for artifact in artifacts
    }
    if (
        len(commits) != 1
        or len(versions) != 1
        or not all(isinstance(v, str) and v for v in versions)
    ):
        raise ValueError("experiment mixes source commits or OR-Tools versions")
    arm_controls: dict[str, Mapping[str, Any]] = {}
    for artifact in artifacts:
        identity = artifact["spec"]
        controls = {
            key: value for key, value in identity.items() if key not in {"trial_id", "repetition"}
        }
        previous = arm_controls.setdefault(identity["arm_id"], controls)
        if controls != previous:
            raise ValueError("experiment arm controls drift across repetitions")

    baseline_by_repetition = {
        (spec.arm_id, spec.repetition): artifact["spec"]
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
        baseline = baseline_by_repetition.get((spec.baseline_arm_id, spec.repetition))
        if baseline is None:
            raise ValueError("experiment arm has no matching baseline repetition")
        changed = _changed_factor_controls(baseline, artifact["spec"])
        allowed = allowed_changes.get(spec.factor, frozenset())
        if not changed or not changed <= allowed:
            raise ValueError("experiment arm changes more than its declared factor")
        if spec.factor in {"objective", "t13"} and not spec.diagnostic_only:
            raise ValueError("objective and T13 arms must be diagnostic only")
        if spec.factor == "t13":
            base_spec = next(item for item in specs if item.trial_id == baseline["trial_id"])
            _validate_t13_variant(
                base_spec.input_bundle,
                spec.input_bundle,
                spec.arm_id.removeprefix("t13-"),
            )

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
    for rows in grouped.values():
        repetitions = [row.get("repetition") for row in rows]
        if len(set(repetitions)) != len(repetitions):
            raise ValueError("duplicate experiment arm repetition cannot enter matrix selection")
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


def _screening_summary(manifest: Mapping[str, Any]) -> dict[str, Any]:
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in manifest["trials"]:
        grouped[row["arm_id"]].append(row)
    summary: dict[str, Any] = {}
    for arm_id, rows in sorted(grouped.items()):
        status_counts = {status: 0 for status in sorted(ALL_STATUSES)}
        for row in rows:
            status_counts[row["status"]] += 1
        publishable_metrics = [row["metrics"] for row in rows if row["metrics"] is not None]
        summary[arm_id] = {
            "status_counts": status_counts,
            "publishable": len(publishable_metrics),
            "first_feasible_time_s": [
                metrics["first_feasible_time_s"] for metrics in publishable_metrics
            ],
            "objective_vectors": [metrics["objective_vector"] for metrics in publishable_metrics],
            "tier_results": [metrics["tier_results"] for metrics in publishable_metrics],
            "workload_gap_to_lower_bound_minutes": [
                metrics["workload_gap_to_lower_bound_minutes"] for metrics in publishable_metrics
            ],
            "fairness_actual_spread": [
                metrics["fairness_actual_spread"] for metrics in publishable_metrics
            ],
            "model": [metrics["model"] for metrics in publishable_metrics],
            "timing_s": [metrics["timing_s"] for metrics in publishable_metrics],
        }
    return summary


def _write_bound_json(path: Path, value: Mapping[str, Any]) -> None:
    if path.exists():
        existing = json.loads(path.read_text(encoding="utf-8"))
        if existing != value:
            raise ValueError(f"existing artifact differs from recomputed content: {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    temporary.replace(path)


def run_screening(
    specs: Sequence[TrialSpec],
    *,
    source_commit: str,
    out_dir: Path,
    manifest_path: Path,
) -> dict[str, Any]:
    """Run or resume every screening trial serially, then freeze its manifest."""
    if len(specs) != 8 * SCREEN_REPETITIONS:
        raise ValueError("screening requires exactly eight arms and three repetitions")
    base = next((spec.input_bundle for spec in specs if spec.arm_id == "baseline"), None)
    variants = {
        spec.arm_id.removeprefix("t13-"): spec.input_bundle
        for spec in specs
        if spec.factor == "t13"
    }
    if base is None:
        raise ValueError("screening has no registered baseline")
    registered = screening_specs(base, variants)
    if [spec.identity(source_commit=source_commit) for spec in specs] != [
        spec.identity(source_commit=source_commit) for spec in registered
    ]:
        raise ValueError("screening controls or order differ from registration")
    paths: list[Path] = []
    for position, spec in enumerate(specs, start=1):
        path = out_dir / f"{spec.trial_id}.json"
        artifact = write_trial_artifact(spec, path, source_commit=source_commit)
        paths.append(path)
        print(
            f"[{position}/{len(specs)}] {spec.trial_id}: {artifact['status']}",
            flush=True,
        )
    manifest = build_experiment_manifest(specs, paths)
    manifest["summary"] = _screening_summary(manifest)
    manifest["unavailable_arms"] = [
        {
            "arm_id": "hint-certified-witness",
            "status": "unavailable",
            "reason": "no same-input certified witness",
        }
    ]
    manifest["selected_for_matrix"] = list(select_for_matrix(manifest))
    _write_bound_json(manifest_path, manifest)
    return manifest


def _read_json_object(path: Path) -> Mapping[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise ValueError(f"JSON file must contain an object: {path}")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    ci = subparsers.add_parser("ci-mechanism")
    ci.add_argument("--source-commit", required=True)
    ci.add_argument("--out", type=Path, required=True)
    full_ci = subparsers.add_parser("full-hint-ci")
    full_ci.add_argument("--source-commit", required=True)
    full_ci.add_argument("--out", type=Path, required=True)
    full = subparsers.add_parser("full-hint")
    full.add_argument("--source-commit", required=True)
    full.add_argument("--base", type=Path, required=True)
    full.add_argument("--out-dir", type=Path, required=True)
    full.add_argument("--manifest", type=Path, required=True)
    screening = subparsers.add_parser("screening")
    screening.add_argument("--source-commit", required=True)
    screening.add_argument("--base", type=Path, required=True)
    screening.add_argument("--monthly", type=Path, required=True)
    screening.add_argument("--rolling", type=Path, required=True)
    screening.add_argument("--combined", type=Path, required=True)
    screening.add_argument("--out-dir", type=Path, required=True)
    screening.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()
    _verify_execution_source(args.source_commit)

    if args.command in {"ci-mechanism", "full-hint-ci"}:
        bundle = (
            run_ci_mechanism(source_commit=args.source_commit)
            if args.command == "ci-mechanism"
            else run_full_hint_ci(source_commit=args.source_commit)
        )
        _write_bound_json(args.out, bundle)
        return

    base = _read_json_object(args.base)
    if args.command == "full-hint":
        run_full_hint_screening(
            full_hint_specs(base),
            source_commit=args.source_commit,
            out_dir=args.out_dir,
            manifest_path=args.manifest,
        )
        return
    variants = {
        "monthly": _read_json_object(args.monthly),
        "rolling": _read_json_object(args.rolling),
        "combined": _read_json_object(args.combined),
    }
    run_screening(
        screening_specs(base, variants),
        source_commit=args.source_commit,
        out_dir=args.out_dir,
        manifest_path=args.manifest,
    )


def _verify_execution_source(source_commit: str) -> None:
    """Bind execution to real committed implementation; offline validation stays portable."""
    root = Path(__file__).resolve().parents[2]
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if head != source_commit:
        raise ValueError("source commit must equal the current checkout HEAD")
    changed = subprocess.run(
        [
            "git",
            "status",
            "--porcelain",
            "--untracked-files=all",
            "--",
            "engine",
            "tools/bench",
            "tools/synth",
        ],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    if changed.strip():
        raise ValueError("source commit cannot identify modified or untracked implementation files")


if __name__ == "__main__":
    main()
