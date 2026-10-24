"""Run and independently validate one observed S18 benchmark solve."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import date, timedelta
from math import isfinite
from pathlib import Path
from typing import Any

from s18_quality import quality_report
from s18_supply_audit import audit_workload_supply
from s18_witness import ruleset_fingerprint

from nsched_engine.compile import ModelBuilder
from nsched_engine.compile.model_builder import TIERS, model_counts
from nsched_engine.problem import fingerprint, parse_problem
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.solve import SolveOptions, SolveResult, solve

RUN_SCHEMA_VERSION = "nsched-s18-run/v1"
COMPACT_RUN_SCHEMA_VERSION = "nsched-s18-run/v2"
HINT_RUN_SCHEMA_VERSION = "nsched-s18-run/v3"


def validate_feasibility_budget(
    control: Mapping[str, Any],
    stats: Mapping[str, Any],
    calls: Sequence[Mapping[str, Any]],
    tiers: Sequence[str],
) -> None:
    """Validate explicit new controls; historical missing fields mean tier_share."""
    if "feasibility_budget" not in control:
        if any(
            key in stats for key in ("feasibility_budget_mode", "feasibility_remaining_before_s")
        ):
            raise ValueError("missing feasibility budget control")
        return
    mode = control["feasibility_budget"]
    remaining = stats.get("feasibility_remaining_before_s")
    if mode not in ("tier_share", "remaining") or stats.get("feasibility_budget_mode") != mode:
        raise ValueError("feasibility budget mode disagrees with stats")
    if (
        isinstance(remaining, bool)
        or not isinstance(remaining, int | float)
        or not isfinite(remaining)
        or remaining < 0
        or remaining > stats["time_limit_s"]
    ):
        raise ValueError("invalid feasibility remaining time")
    if mode == "remaining":
        expected = remaining
    else:
        weights = (
            [2, *(6 if t == "high" else 1 for t in tiers)]
            if stats.get("budget_strategy") == "high_first" and "high" in tiers
            else [len(tiers) or 1, *([1] * len(tiers))]
        )
        expected = remaining * weights[0] / sum(weights)
    if not calls or calls[0].get("budget_s") != expected:
        raise ValueError("feasibility allocation differs from same remaining reading")


TRACE_SCHEMA_VERSION = "nsched-solve-trace/v1"
LEGACY_OBJECTIVE_OBSERVATION_SCHEMA_VERSION = "nsched-s18-objectives/v1"
OBJECTIVE_OBSERVATION_SCHEMA_VERSION = "nsched-s18-objectives/v2"
ENGINE_CLOCK_ABSOLUTE_TOLERANCE_S = 0.01
ENGINE_CLOCK_RELATIVE_TOLERANCE = 0.01
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
FINGERPRINT_RE = re.compile(r"sha256:[0-9a-f]{64}")
Roster = dict[tuple[str, date], str]


def _identified_problem(input_bundle: Mapping[str, Any]) -> ValidatedProblem:
    if input_bundle.get("schema_version") != "nsched-benchmark-input/v1":
        raise ValueError("benchmark input schema version is not v1")
    case_id = input_bundle.get("case_id")
    if not isinstance(case_id, str) or not case_id:
        raise ValueError("benchmark input case id must be a non-empty string")
    if type(input_bundle.get("data_seed")) is not int:
        raise ValueError("benchmark input data seed must be an integer")
    expected_fingerprint = input_bundle.get("fingerprint")
    if (
        not isinstance(expected_fingerprint, str)
        or FINGERPRINT_RE.fullmatch(expected_fingerprint) is None
    ):
        raise ValueError("benchmark input problem fingerprint is invalid")
    payload = input_bundle.get("payload")
    if not isinstance(payload, Mapping):
        raise ValueError("benchmark input bundle has no object payload")
    parsed = parse_problem(payload)
    if parsed.problem is None:
        raise ValueError(f"benchmark input payload is invalid: {parsed.issues!r}")
    actual = fingerprint(parsed.problem)
    if expected_fingerprint != actual:
        raise ValueError("benchmark input problem fingerprint does not match its payload")
    return parsed.problem


def _input_identity(input_bundle: Mapping[str, Any], problem: ValidatedProblem) -> dict[str, Any]:
    return {
        "case_id": input_bundle["case_id"],
        "data_seed": input_bundle["data_seed"],
        "problem_fingerprint": input_bundle["fingerprint"],
        "ruleset_fingerprint": ruleset_fingerprint(problem),
        "input_schema_version": input_bundle["schema_version"],
    }


def _encode_roster(roster: Mapping[tuple[str, date], str]) -> list[dict[str, str]]:
    return [
        {"staff_id": staff_id, "date": day.isoformat(), "shift_code": shift_code}
        for (staff_id, day), shift_code in sorted(roster.items())
    ]


def _encode_compact_roster(
    problem: ValidatedProblem, roster: Mapping[tuple[str, date], str]
) -> dict[str, Any]:
    days = (problem.horizon.end - problem.horizon.start).days + 1
    return {
        "start": problem.horizon.start.isoformat(),
        "rows": {
            member.id: [
                roster[(member.id, problem.horizon.start + timedelta(days=offset))]
                for offset in range(days)
            ]
            for member in sorted(problem.staff, key=lambda item: item.id)
        },
    }


def _decode_roster(
    problem: ValidatedProblem,
    raw: object,
    *,
    label: str,
    encoding: str = "cells",
) -> Roster:
    if encoding == "staff_rows":
        if not isinstance(raw, Mapping) or set(raw) != {"start", "rows"}:
            raise ValueError(f"{label} roster must be a staff_rows object")
        if raw.get("start") != problem.horizon.start.isoformat():
            raise ValueError(f"{label} roster start does not match the problem horizon")
        rows = raw.get("rows")
        if not isinstance(rows, Mapping):
            raise ValueError(f"{label} roster rows must be an object")
        staff_ids = {member.id for member in problem.staff}
        if set(rows) != staff_ids:
            raise ValueError(f"{label} roster staff set does not match the problem")
        shift_codes = {shift.code for shift in problem.shift_types}
        days = (problem.horizon.end - problem.horizon.start).days + 1
        roster: Roster = {}
        for staff_id in sorted(staff_ids):
            row = rows[staff_id]
            if not isinstance(row, list) or len(row) != days:
                raise ValueError(f"{label} roster row for {staff_id} is not complete")
            if not all(isinstance(code, str) and code in shift_codes for code in row):
                raise ValueError(f"{label} roster row for {staff_id} has an unknown shift")
            for offset, code in enumerate(row):
                roster[(staff_id, problem.horizon.start + timedelta(days=offset))] = code
        return roster
    if encoding != "cells":
        raise ValueError(f"{label} roster encoding is unsupported")
    if not isinstance(raw, list):
        raise ValueError(f"{label} roster must be a list")
    roster: Roster = {}
    staff_ids = {member.id for member in problem.staff}
    shift_codes = {shift.code for shift in problem.shift_types}
    days = (problem.horizon.end - problem.horizon.start).days + 1
    expected = {
        (staff_id, problem.horizon.start + timedelta(days=offset))
        for staff_id in staff_ids
        for offset in range(days)
    }
    for cell in raw:
        if not isinstance(cell, Mapping):
            raise ValueError(f"{label} roster cell must be an object")
        if set(cell) != {"staff_id", "date", "shift_code"}:
            raise ValueError(f"{label} roster cell has unexpected fields")
        staff_id = cell.get("staff_id")
        day_text = cell.get("date")
        shift_code = cell.get("shift_code")
        if not isinstance(staff_id, str) or staff_id not in staff_ids:
            raise ValueError(f"{label} roster has an unknown staff id")
        if not isinstance(day_text, str):
            raise ValueError(f"{label} roster date must be a string")
        try:
            day = date.fromisoformat(day_text)
        except ValueError as exc:
            raise ValueError(f"{label} roster date is invalid") from exc
        if not isinstance(shift_code, str) or shift_code not in shift_codes:
            raise ValueError(f"{label} roster has an unknown shift code")
        key = (staff_id, day)
        if key in roster:
            raise ValueError(f"{label} roster contains a duplicate cell")
        roster[key] = shift_code
    if set(roster) != expected:
        raise ValueError(f"{label} roster is not complete for the problem horizon")
    return roster


def _soft_measures(raw: object, *, label: str) -> dict[str, int]:
    if not isinstance(raw, Mapping) or not all(
        isinstance(key, str) and isinstance(value, int) for key, value in raw.items()
    ):
        raise ValueError(f"{label} measures must be an integer-valued object")
    return dict(raw)


def _snapshot_record(
    problem: ValidatedProblem,
    supply_audit: Any,
    *,
    kind: str,
    tier: str | None,
    source: str,
    roster: Mapping[tuple[str, date], str],
    solver_measures: Mapping[str, int],
    compact_rosters: bool,
) -> dict[str, Any]:
    report = quality_report(problem, roster, solver_measures, supply_audit)
    consistency = report["soft_consistency"]
    return {
        "kind": kind,
        "tier": tier,
        "source": source,
        "roster": (
            _encode_compact_roster(problem, roster) if compact_rosters else _encode_roster(roster)
        ),
        "hard_violations": 0,
        "solver_measures": dict(sorted(solver_measures.items())),
        "checker_measures": consistency["checker_measures"],
        "objective_vector": consistency["objective_vector"],
        "quality": report,
    }


def _model_sample_record(sample: Any) -> dict[str, Any]:
    record = asdict(sample)
    record["template_deltas"] = list(record["template_deltas"])
    return record


def _objective_for_tier(
    problem: ValidatedProblem,
    measures: Mapping[str, int],
    tier: str,
    optimized_rule_ids: frozenset[str],
) -> int:
    return sum(
        rule.weight * measures[rule.id]
        for rule in problem.rules
        if rule.priority == tier and rule.id in optimized_rule_ids
    )


def _rule_ids_sha256(rule_ids: frozenset[str]) -> str:
    payload = "\n".join(sorted(rule_ids)).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def build_run_bundle(
    input_bundle: Mapping[str, Any],
    result: SolveResult,
    options: SolveOptions,
    *,
    source_commit: str,
    compact_rosters: bool = False,
) -> dict[str, Any]:
    """Build a self-contained, independently checkable observation artifact."""
    problem = _identified_problem(input_bundle)
    if COMMIT_RE.fullmatch(source_commit) is None:
        raise ValueError("source commit must be a 40-character lowercase hexadecimal commit")
    if result.roster is None or not result.publishable:
        raise ValueError("observed S18 run must contain a publishable roster")
    if result.trace is None or result.trace.schema_version != TRACE_SCHEMA_VERSION:
        raise ValueError("observed S18 run requires an enabled v1 solve trace")
    if not all(isinstance(value, int | float | str | bool) for value in result.stats.values()):
        raise ValueError("engine stats must remain scalar")

    supply_audit = audit_workload_supply(problem)
    all_soft_rule_ids = frozenset(rule.id for rule in problem.rules if rule.priority != "hard")
    optimized_rule_ids = options.optimized_rule_ids or all_soft_rule_ids
    snapshots = [
        _snapshot_record(
            problem,
            supply_audit,
            kind=item.kind,
            tier=item.tier,
            source=item.source,
            roster=item.roster,
            solver_measures=item.solver_measures,
            compact_rosters=compact_rosters,
        )
        for item in result.trace.snapshots
    ]
    final_snapshot = next((item for item in reversed(snapshots) if item["kind"] == "final"), None)
    if final_snapshot is None:
        raise ValueError("observed S18 trace has no final snapshot")
    roster_encoding = "staff_rows" if compact_rosters else "cells"
    if (
        _decode_roster(
            problem,
            final_snapshot["roster"],
            label="final",
            encoding=roster_encoding,
        )
        != result.roster
    ):
        raise ValueError("final trace roster differs from the solve result")
    result_soft_measures = {
        rule.id: result.measures[rule.id] for rule in problem.rules if rule.priority != "hard"
    }
    if final_snapshot["checker_measures"] != result_soft_measures:
        raise ValueError("final checker measures differ from the solve result")
    if final_snapshot["solver_measures"] != result.solver_measures:
        raise ValueError("final solver measures differ from the solve result")

    tier_snapshots = {item["tier"]: item for item in snapshots if item["kind"] == "tier_end"}
    tier_calls = {item.tier: item for item in result.trace.solver_calls if item.phase == "tier"}
    stage_quality: list[dict[str, Any]] = []
    for stage in result.stages:
        snapshot = tier_snapshots.get(stage.tier)
        if snapshot is None:
            raise ValueError(f"observed S18 trace has no tier_end snapshot for {stage.tier}")
        solver_call = tier_calls.get(stage.tier)
        if solver_call is None:
            raise ValueError(f"observed S18 trace has no solver call for {stage.tier}")
        checker_objective = _objective_for_tier(
            problem,
            snapshot["checker_measures"],
            stage.tier,
            optimized_rule_ids,
        )
        final_objective = _objective_for_tier(
            problem,
            final_snapshot["checker_measures"],
            stage.tier,
            optimized_rule_ids,
        )
        stage_quality.append(
            {
                "tier": stage.tier,
                "solver_objective_at_stage_end": stage.objective,
                "checker_objective_at_stage_end": checker_objective,
                "objective_in_final_roster": final_objective,
                "best_objective_bound": stage.bound,
                "optimal": stage.optimal,
                "budget_s": solver_call.budget_s,
                "engine_elapsed_s": stage.seconds,
                "solver_wall_time_s": solver_call.wall_time_s,
                "cp_sat_status": solver_call.cp_sat_status,
                "end_reason": solver_call.outcome,
            }
        )

    bundle: dict[str, Any] = {
        "schema_version": HINT_RUN_SCHEMA_VERSION,
        "roster_encoding": roster_encoding,
        "input": _input_identity(input_bundle, problem),
        "run": {
            "source_commit": source_commit,
            "objective_observation_schema_version": OBJECTIVE_OBSERVATION_SCHEMA_VERSION,
            "search_seed": options.seed,
            "workers": options.workers,
            "time_limit_s": options.time_limit_s,
            "diagnose": options.diagnose,
            "diagnose_time_limit_s": options.diagnose_time_limit_s,
            "max_conflicts": options.max_conflicts,
            "capture_trace": options.capture_trace,
            "budget_strategy": options.budget_strategy,
            "feasibility_budget": options.feasibility_budget,
            "hint_mode": options.hint_mode,
            "optimized_rule_ids": (
                None if options.optimized_rule_ids is None else sorted(options.optimized_rule_ids)
            ),
            "status": result.status,
            "ortools_version": result.stats.get("ortools_version"),
        },
        "engine_stats": dict(result.stats),
        "model_samples": [_model_sample_record(item) for item in result.trace.model_samples],
        "solver_calls": objective_observation_records(
            [asdict(item) for item in result.trace.solver_calls]
        ),
        "snapshots": snapshots,
        "stage_quality": stage_quality,
        "final_quality": final_snapshot["quality"],
    }
    if compact_rosters:
        bundle["roster_encoding"] = "staff_rows"
    validate_run_bundle(input_bundle, bundle)
    return bundle


def _mapping_list(raw: object, *, label: str) -> list[Mapping[str, Any]]:
    if not isinstance(raw, list) or not all(isinstance(item, Mapping) for item in raw):
        raise ValueError(f"{label} must be a list of objects")
    return raw


def objective_observation_records(
    solver_calls: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Add response classifications derived from the raw and returned-solution objectives."""
    records: list[dict[str, Any]] = []
    for call in solver_calls:
        record = dict(call)
        response_objective = record.get("response_objective")
        solution_objective = record.get("solution_objective")
        if response_objective is None or solution_objective is None:
            record["response_objective_status"] = None
        else:
            delta = response_objective - solution_objective
            record["objective_delta"] = delta
            record["response_objective_status"] = (
                "consistent"
                if delta == 0
                else "response_above_solution"
                if delta > 0
                else "response_below_solution"
            )
        records.append(record)
    return records


def validate_objective_observations(
    run: Mapping[str, Any], solver_calls: list[Mapping[str, Any]]
) -> None:
    """Validate additive telemetry without inventing it for historical artifacts."""
    legacy_fields = ("response_objective", "objective_delta")
    v2_fields = (
        *legacy_fields,
        "solution_objective",
        "solution_info",
        "response_objective_status",
    )
    version = run.get("objective_observation_schema_version")
    if version is None:
        if "objective_observation_schema_version" in run or any(
            field in call for call in solver_calls for field in v2_fields
        ):
            raise ValueError("response objective observations require a schema version")
        return
    if version not in {
        LEGACY_OBJECTIVE_OBSERVATION_SCHEMA_VERSION,
        OBJECTIVE_OBSERVATION_SCHEMA_VERSION,
    }:
        raise ValueError("unsupported response objective observation schema version")
    if version == LEGACY_OBJECTIVE_OBSERVATION_SCHEMA_VERSION and any(
        field in call
        for call in solver_calls
        for field in (
            "solution_objective",
            "solution_info",
            "response_objective_status",
        )
    ):
        raise ValueError("v1 objective observations must not contain v2 solution fields")

    fields = legacy_fields if version == LEGACY_OBJECTIVE_OBSERVATION_SCHEMA_VERSION else v2_fields
    for call in solver_calls:
        if any(field not in call for field in fields):
            raise ValueError("response objective observation fields are missing")
        response_objective = call["response_objective"]
        delta = call["objective_delta"]
        solution_objective = call.get("solution_objective")
        solution_info = call.get("solution_info")
        response_status = call.get("response_objective_status")
        has_quality_solution = call.get("phase") == "tier" and call.get("outcome") in {
            "proven_optimal",
            "feasible_not_proven",
        }
        if not has_quality_solution:
            if any(
                value is not None
                for value in (
                    response_objective,
                    delta,
                    solution_objective,
                    solution_info,
                    response_status,
                )
            ):
                raise ValueError("response objective requires a quality-stage solution")
            continue
        exact_objective = call.get("objective")
        numeric_values = [response_objective, exact_objective, delta]
        if version == OBJECTIVE_OBSERVATION_SCHEMA_VERSION:
            numeric_values.append(solution_objective)
        for value in numeric_values:
            if isinstance(value, bool) or not isinstance(value, int | float) or not isfinite(value):
                raise ValueError("response objective observations must be finite numbers")
        if version == LEGACY_OBJECTIVE_OBSERVATION_SCHEMA_VERSION:
            expected_delta = response_objective - exact_objective
        else:
            if solution_objective != exact_objective:
                raise ValueError("solution objective differs from the exact tier objective")
            if not isinstance(solution_info, str) or not solution_info:
                raise ValueError("quality-stage solution info must be a non-empty string")
            expected_delta = response_objective - solution_objective
            expected_status = (
                "consistent"
                if expected_delta == 0
                else "response_above_solution"
                if expected_delta > 0
                else "response_below_solution"
            )
            if response_status != expected_status:
                raise ValueError("response objective status differs from the recorded delta")
        if delta != expected_delta:
            raise ValueError("response objective delta differs from the recorded objectives")


def validate_hint_observations(
    calls: Sequence[Mapping[str, Any]],
    mode: object,
    *,
    assignment_variables: int,
    model_variables_total: int,
    required: bool,
) -> None:
    """Check observed counts and full-solution lineage, including failed calls."""
    if mode not in {
        "none",
        "current_assignment",
        "certified_witness",
        "current_solution",
    }:
        raise ValueError("hint mode is invalid")
    fields = {"hint_variable_count", "hint_sha256", "solution_sha256"}
    check_evidence = required or any(fields.intersection(call) for call in calls)
    last_solution = None
    for position, call in enumerate(calls):
        source = "none"
        if position == 0 and mode == "certified_witness":
            source = "certified_witness"
        elif position > 0 and mode != "none":
            source = "current_solution" if mode == "current_solution" else "current_assignment"
        if call.get("hint_source") != source:
            raise ValueError("hint source differs from declared controls")
        if not check_evidence:
            continue
        if not fields.issubset(call):
            raise ValueError("hint observation fields are required")
        expected_count = (
            0
            if source == "none"
            else model_variables_total
            if source == "current_solution"
            else assignment_variables
        )
        if (
            type(call["hint_variable_count"]) is not int
            or call["hint_variable_count"] != expected_count
        ):
            raise ValueError("hint variable count differs from the compiled model")
        hint_hash, solution_hash = call["hint_sha256"], call["solution_sha256"]
        if mode != "current_solution":
            if hint_hash is not None or solution_hash is not None:
                raise ValueError("hint hashes are only collected for full solution mode")
            continue
        if position == 0:
            if hint_hash is not None:
                raise ValueError("initial full solution hint must be absent")
        elif last_solution is None or hint_hash != last_solution:
            raise ValueError("hint hash does not carry the latest successful full solution")
        if call.get("cp_sat_status") in {"OPTIMAL", "FEASIBLE"}:
            if (
                not isinstance(solution_hash, str)
                or FINGERPRINT_RE.fullmatch(solution_hash) is None
            ):
                raise ValueError("successful full solution hint requires a solution hash")
            last_solution = solution_hash
        elif solution_hash is not None:
            raise ValueError("unsuccessful call must not claim a full solution hint hash")


def validate_run_bundle(input_bundle: Mapping[str, Any], run_bundle: Mapping[str, Any]) -> None:
    """Recompute every roster-derived value and reject an inconsistent artifact."""
    problem = _identified_problem(input_bundle)
    schema_version = run_bundle.get("schema_version")
    if schema_version not in {
        RUN_SCHEMA_VERSION,
        COMPACT_RUN_SCHEMA_VERSION,
        HINT_RUN_SCHEMA_VERSION,
    }:
        raise ValueError("unsupported S18 run schema version")
    if schema_version == HINT_RUN_SCHEMA_VERSION:
        roster_encoding = run_bundle.get("roster_encoding")
        if roster_encoding not in {"staff_rows", "cells"}:
            raise ValueError("v3 S18 run roster encoding must be explicit")
    elif schema_version == COMPACT_RUN_SCHEMA_VERSION:
        if run_bundle.get("roster_encoding") != "staff_rows":
            raise ValueError("v2 S18 run roster encoding must be staff_rows")
        roster_encoding = "staff_rows"
    else:
        if "roster_encoding" in run_bundle:
            raise ValueError("v1 S18 run must not declare a roster encoding")
        roster_encoding = "cells"
    identity = run_bundle.get("input")
    if not isinstance(identity, Mapping):
        raise ValueError("S18 run has no input identity")
    if identity.get("problem_fingerprint") != input_bundle.get("fingerprint"):
        raise ValueError("S18 run problem fingerprint does not match its input")
    if dict(identity) != _input_identity(input_bundle, problem):
        raise ValueError("S18 run input identity does not match its frozen input")

    run = run_bundle.get("run")
    if not isinstance(run, Mapping):
        raise ValueError("S18 run metadata must be an object")
    source_commit = run.get("source_commit")
    if not isinstance(source_commit, str) or COMMIT_RE.fullmatch(source_commit) is None:
        raise ValueError("S18 run source commit is invalid")
    if "data_seed" in run or "search_seed" in identity:
        raise ValueError("data seed and search seed belong to different identities")
    if type(run.get("search_seed")) is not int:
        raise ValueError("run search seed must be an integer")
    if type(run.get("workers")) is not int or run["workers"] < 1:
        raise ValueError("run workers must be a positive integer")
    if not isinstance(run.get("time_limit_s"), int | float) or run["time_limit_s"] <= 0:
        raise ValueError("run time limit must be positive")

    stats = run_bundle.get("engine_stats")
    if not isinstance(stats, Mapping) or not all(
        isinstance(key, str) and isinstance(value, int | float | str | bool)
        for key, value in stats.items()
    ):
        raise ValueError("engine stats must be a scalar-valued object")
    if stats.get("stats_schema_version") != "nsched-solve-stats/v3":
        raise ValueError("engine stats schema is not v3")
    expected_stats = {
        "legacy_fields_version": "nsched-solve-stats/v2",
        "model_size_phase": "compiled_before_tier_bounds",
        "solver_wall_time_scope": "main_schedule_solves",
        "diagnosis_solver_wall_time_scope": "diagnostic_subsolves",
        "diagnosis_solver_calls": 0,
        "diagnosis_solver_wall_time_s": 0.0,
    }
    if any(stats.get(key) != value for key, value in expected_stats.items()):
        raise ValueError("engine stats compatibility or timing scope is invalid")
    if stats.get("seed") != stats.get("search_seed"):
        raise ValueError("engine stats legacy seed differs from search seed")
    if stats.get("num_variables") != stats.get("model_variables_total"):
        raise ValueError("engine stats legacy variable count differs from v3")
    if stats.get("num_constraints") != stats.get("model_constraints_total"):
        raise ValueError("engine stats legacy constraint count differs from v3")
    if stats.get("wall_time_s") != stats.get("engine_wall_time_s"):
        raise ValueError("engine stats legacy wall time differs from end-to-end time")
    for run_key, stats_key in (
        ("search_seed", "search_seed"),
        ("workers", "workers"),
        ("time_limit_s", "time_limit_s"),
        ("ortools_version", "ortools_version"),
    ):
        if run.get(run_key) != stats.get(stats_key):
            raise ValueError(f"run {run_key} differs from engine stats")
    if run.get("capture_trace") is not True or run.get("diagnose") is not False:
        raise ValueError("S18 observed run must enable trace and disable diagnosis")
    if (
        not isinstance(run.get("diagnose_time_limit_s"), int | float)
        or run["diagnose_time_limit_s"] < 0
    ):
        raise ValueError("run diagnosis time limit must be non-negative")
    if type(run.get("max_conflicts")) is not int or run["max_conflicts"] < 1:
        raise ValueError("run max conflicts must be a positive integer")
    if "budget_strategy" in run:
        if run.get("budget_strategy") not in {"current", "high_first"}:
            raise ValueError("run budget strategy is invalid")
        if stats.get("budget_strategy") != run.get("budget_strategy"):
            raise ValueError("run budget strategy differs from engine stats")
    if "hint_mode" in run:
        if run.get("hint_mode") not in {
            "none",
            "current_assignment",
            "certified_witness",
            "current_solution",
        }:
            raise ValueError("run hint mode is invalid")
        if stats.get("hint_mode") != run.get("hint_mode"):
            raise ValueError("run hint mode differs from engine stats")
    if schema_version != HINT_RUN_SCHEMA_VERSION and (
        run.get("hint_mode") == "current_solution" or stats.get("hint_mode") == "current_solution"
    ):
        raise ValueError("full solution hint requires run schema v3")
    if "hint_mode" not in run and "hint_mode" in stats:
        raise ValueError("run hint mode is missing while engine stats declare one")
    if schema_version == HINT_RUN_SCHEMA_VERSION and "hint_mode" not in run:
        raise ValueError("v3 requires declared hint mode")

    all_soft_rule_ids = frozenset(rule.id for rule in problem.rules if rule.priority != "hard")
    if "optimized_rule_ids" in run:
        raw_optimized_rule_ids = run.get("optimized_rule_ids")
        if raw_optimized_rule_ids is None:
            optimized_rule_ids = all_soft_rule_ids
            objective_scope = "all"
        elif (
            isinstance(raw_optimized_rule_ids, list)
            and raw_optimized_rule_ids
            and all(isinstance(item, str) for item in raw_optimized_rule_ids)
            and raw_optimized_rule_ids == sorted(set(raw_optimized_rule_ids))
        ):
            optimized_rule_ids = frozenset(raw_optimized_rule_ids)
            objective_scope = "selected"
            invalid = optimized_rule_ids - all_soft_rule_ids
            if invalid:
                raise ValueError("run optimized rule ids must name soft rules")
        else:
            raise ValueError("run optimized rule ids are invalid")
        expected_objective_stats = {
            "objective_scope": objective_scope,
            "optimized_rule_count": len(optimized_rule_ids),
            "optimized_rule_ids_sha256": _rule_ids_sha256(optimized_rule_ids),
        }
        if any(stats.get(key) != value for key, value in expected_objective_stats.items()):
            raise ValueError("run optimized rule ids differ from engine stats")
    else:
        optimized_rule_ids = all_soft_rule_ids

    expected_builder = ModelBuilder(problem, collect_model_stats=True).build()
    expected_tiers = [
        tier
        for tier in TIERS
        if expected_builder.tier_objective(tier, optimized_rule_ids) is not None
    ]
    solver_calls = _mapping_list(run_bundle.get("solver_calls"), label="solver calls")
    validate_feasibility_budget(run, stats, solver_calls, expected_tiers)
    expected_calls = [
        ("feasibility", None),
        *(("tier", tier) for tier in expected_tiers),
    ]
    if [(item.get("phase"), item.get("tier")) for item in solver_calls] != expected_calls:
        raise ValueError("solver calls do not match the problem's active tier lifecycle")
    if "hint_mode" in run:
        validate_hint_observations(
            solver_calls,
            run["hint_mode"],
            assignment_variables=len(expected_builder.x),
            model_variables_total=len(expected_builder.model.proto.variables),
            required=schema_version == HINT_RUN_SCHEMA_VERSION,
        )
    elif any("hint_source" in item for item in solver_calls):
        raise ValueError("solver call hint source requires declared run hint mode")
    allowed_outcomes = {
        "proven_optimal",
        "proven_infeasible",
        "feasible_not_proven",
        "no_solution_or_proof",
        "solver_error",
    }
    status_outcomes = {
        "OPTIMAL": "proven_optimal",
        "FEASIBLE": "feasible_not_proven",
        "INFEASIBLE": "proven_infeasible",
        "UNKNOWN": "no_solution_or_proof",
        "MODEL_INVALID": "solver_error",
    }
    for item in solver_calls:
        if item.get("response_size_phase") != "solver_response_after_presolve":
            raise ValueError("solver call response size phase is invalid")
        if item.get("outcome") not in allowed_outcomes:
            raise ValueError("solver call outcome is invalid")
        expected_outcome = status_outcomes.get(str(item.get("cp_sat_status")), "solver_error")
        if item.get("outcome") != expected_outcome:
            raise ValueError("solver call status and outcome disagree")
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
            if not isinstance(item.get(key), int) or item[key] < 0:
                raise ValueError(f"solver call {key} must be a non-negative integer")
        for key in ("budget_s", "wall_time_s", "deterministic_time_s"):
            if not isinstance(item.get(key), int | float) or item[key] < 0:
                raise ValueError(f"solver call {key} must be non-negative")
    if solver_calls[0].get("objective") is not None or solver_calls[0].get("bound") is not None:
        raise ValueError("feasibility solver call must not claim a quality objective")
    if solver_calls[0].get("outcome") not in {"proven_optimal", "feasible_not_proven"}:
        raise ValueError("publishable run has no feasible feasibility-stage solution")
    if any(
        item.get("outcome") not in {"proven_optimal", "feasible_not_proven", "no_solution_or_proof"}
        for item in solver_calls[1:]
    ):
        raise ValueError("publishable run contains an invalid tier outcome")
    first_solution_time = solver_calls[0].get("first_solution_wall_time_s")
    if (
        not isinstance(first_solution_time, int | float)
        or first_solution_time < 0
        or first_solution_time > solver_calls[0]["wall_time_s"]
    ):
        raise ValueError("first feasible solution time is missing or invalid")
    if any(item.get("first_solution_wall_time_s") is not None for item in solver_calls[1:]):
        raise ValueError("tier solver calls must not claim a first feasible solution time")
    solver_wall_time = sum(float(item["wall_time_s"]) for item in solver_calls)
    if abs(float(stats.get("solver_wall_time_s", -1)) - solver_wall_time) > 1e-9:
        raise ValueError("engine solver wall time differs from the recorded solver calls")
    if stats.get("feasibility_cp_sat_status") != solver_calls[0].get("cp_sat_status"):
        raise ValueError("feasibility status differs from the first solver call")
    if stats.get("cp_sat_status") != solver_calls[-1].get("cp_sat_status"):
        raise ValueError("final CP-SAT status differs from the last solver call")

    snapshots = _mapping_list(run_bundle.get("snapshots"), label="snapshots")
    expected_snapshots = [
        ("first_feasible", None),
        *(("tier_end", tier) for tier in expected_tiers),
        ("final", None),
    ]
    if [(item.get("kind"), item.get("tier")) for item in snapshots] != expected_snapshots:
        raise ValueError("snapshot tier lifecycle order is invalid")
    if snapshots[0].get("source") != "solution_callback":
        raise ValueError("first feasible snapshot is not callback-owned")
    if snapshots[-1].get("source") != "solver_result":
        raise ValueError("final snapshot is not solver-result-owned")
    for position, snapshot in enumerate(snapshots[1:-1], start=1):
        expected_source = (
            "carried_forward"
            if solver_calls[position].get("outcome") == "no_solution_or_proof"
            else "solver_result"
        )
        if snapshot.get("source") != expected_source:
            raise ValueError("tier snapshot source differs from its solver outcome")
        if expected_source == "carried_forward" and (
            snapshot.get("roster") != snapshots[position - 1].get("roster")
            or snapshot.get("solver_measures") != snapshots[position - 1].get("solver_measures")
        ):
            raise ValueError("carried-forward tier snapshot differs from its prior incumbent")

    supply_audit = audit_workload_supply(problem)
    checked: list[dict[str, Any]] = []
    for position, snapshot in enumerate(snapshots):
        label = f"snapshot {position}"
        roster = _decode_roster(
            problem,
            snapshot.get("roster"),
            label=label,
            encoding=roster_encoding,
        )
        solver_measures = _soft_measures(snapshot.get("solver_measures"), label=f"{label} solver")
        try:
            report = quality_report(problem, roster, solver_measures, supply_audit)
        except (KeyError, ValueError) as exc:
            raise ValueError(f"{label} roster or solver measures are invalid: {exc}") from exc
        consistency = report["soft_consistency"]
        if snapshot.get("hard_violations") != 0:
            raise ValueError(f"{label} hard violations must be zero")
        if snapshot.get("checker_measures") != consistency["checker_measures"]:
            raise ValueError(f"{label} checker measures do not match its roster")
        if snapshot.get("objective_vector") != consistency["objective_vector"]:
            raise ValueError(f"{label} objective vector does not match its roster")
        if snapshot.get("quality") != report:
            raise ValueError(f"{label} quality report does not match its roster")
        checked.append(
            {
                "tier": snapshot.get("tier"),
                "objective_vector": consistency["objective_vector"],
                "checker_measures": consistency["checker_measures"],
                "quality": report,
            }
        )

    final = checked[-1]
    if run_bundle.get("final_quality") != final["quality"]:
        raise ValueError("final quality does not match the final roster")
    tier_checked = {tier: checked[position + 1] for position, tier in enumerate(expected_tiers)}
    stages = _mapping_list(run_bundle.get("stage_quality"), label="stage quality")
    if [stage.get("tier") for stage in stages] != expected_tiers:
        raise ValueError("stage quality does not match the active tier lifecycle")
    for position, stage in enumerate(stages):
        tier = stage.get("tier")
        assert isinstance(tier, str)
        solver_call = solver_calls[position + 1]
        stage_objective = _objective_for_tier(
            problem,
            tier_checked[tier]["checker_measures"],
            tier,
            optimized_rule_ids,
        )
        final_objective = _objective_for_tier(
            problem,
            final["checker_measures"],
            tier,
            optimized_rule_ids,
        )
        if stage.get("solver_objective_at_stage_end") != stage_objective:
            raise ValueError(f"{tier} solver objective does not match its stage roster")
        if stage.get("checker_objective_at_stage_end") != stage_objective:
            raise ValueError(f"{tier} checker objective does not match its stage roster")
        if stage.get("objective_in_final_roster") != final_objective:
            raise ValueError(f"{tier} final objective does not match the final roster")
        if not isinstance(final_objective, int) or not isinstance(stage_objective, int):
            raise ValueError(f"{tier} objective is not an integer")
        if final_objective > stage_objective:
            raise ValueError(f"{tier} final objective violates its fixed stage upper bound")
        raw_objective = solver_call.get("objective")
        if solver_call.get("outcome") == "no_solution_or_proof":
            if raw_objective is not None:
                raise ValueError(f"{tier} solver call claims an objective without a new solution")
        elif not isinstance(raw_objective, int | float) or round(raw_objective) != stage_objective:
            raise ValueError(f"{tier} solver-call objective differs from its stage roster")
        raw_bound = solver_call.get("bound")
        expected_bound = round(raw_bound) if isinstance(raw_bound, int | float) else None
        if stage.get("best_objective_bound") != expected_bound:
            raise ValueError(f"{tier} best objective bound differs from its solver response")
        if isinstance(raw_objective, int | float) and isinstance(raw_bound, int | float):
            if raw_bound > raw_objective + 1e-9:
                raise ValueError(f"{tier} solver bound is worse than its incumbent")
            if (
                solver_call.get("outcome") == "proven_optimal"
                and round(raw_bound) != stage_objective
            ):
                raise ValueError(f"{tier} proven-optimal objective and bound disagree")
        if stage.get("optimal") != (solver_call.get("outcome") == "proven_optimal"):
            raise ValueError(f"{tier} optimal flag differs from its solver response")
        for stage_key, call_key in (
            ("budget_s", "budget_s"),
            ("solver_wall_time_s", "wall_time_s"),
            ("cp_sat_status", "cp_sat_status"),
            ("end_reason", "outcome"),
        ):
            if stage.get(stage_key) != solver_call.get(call_key):
                raise ValueError(f"{tier} {stage_key} differs from its solver response")
        elapsed = stage.get("engine_elapsed_s")
        solver_wall_time = stage.get("solver_wall_time_s")
        if (
            isinstance(elapsed, bool)
            or not isinstance(elapsed, int | float)
            or isinstance(solver_wall_time, bool)
            or not isinstance(solver_wall_time, int | float)
        ):
            raise ValueError(f"{tier} actual time is inconsistent with solver wall time")
        elapsed_value = float(elapsed)
        solver_wall_time_value = float(solver_wall_time)
        clock_tolerance = max(
            ENGINE_CLOCK_ABSOLUTE_TOLERANCE_S,
            solver_wall_time_value * ENGINE_CLOCK_RELATIVE_TOLERANCE,
        )
        if (
            elapsed_value < 0
            or solver_wall_time_value < 0
            or elapsed_value + clock_tolerance < solver_wall_time_value
        ):
            raise ValueError(f"{tier} actual time is inconsistent with solver wall time")
        for prior_position, prior_tier in enumerate(expected_tiers[:position]):
            prior_cap = stages[prior_position].get("solver_objective_at_stage_end")
            current_prior_objective = _objective_for_tier(
                problem,
                tier_checked[tier]["checker_measures"],
                prior_tier,
                optimized_rule_ids,
            )
            if (
                not isinstance(prior_cap, int)
                or not isinstance(current_prior_objective, int)
                or current_prior_objective > prior_cap
            ):
                raise ValueError(
                    f"{tier} stage violates the fixed {prior_tier} objective upper bound"
                )

    expected_status = (
        "feasible"
        if not stages
        else "optimal"
        if all(stage.get("optimal") is True for stage in stages)
        else "time_limit"
    )
    if run.get("status") != expected_status:
        raise ValueError("run status does not match the recorded quality stages")

    model_samples = _mapping_list(run_bundle.get("model_samples"), label="model samples")
    expected_model_phases = [
        ("compiled_before_tier_bounds", None),
        *(("after_tier_bound", tier) for tier in expected_tiers),
    ]
    if [(item.get("phase"), item.get("tier")) for item in model_samples] != expected_model_phases:
        raise ValueError("model samples do not match the active tier lifecycle")
    compiled_counts = model_counts(expected_builder.model)
    base_variables = compiled_counts.model_variables_total
    base_constraints = compiled_counts.model_constraints_total
    expected_base = expected_builder.base_model_counts
    expected_deltas = [
        {
            "template": template,
            "model_variables_total": delta.model_variables_total,
            "model_boolean_variables": delta.model_boolean_variables,
            "model_integer_variables": delta.model_integer_variables,
            "model_constraints_total": delta.model_constraints_total,
        }
        for template, delta in sorted(expected_builder.template_model_deltas.items())
    ]
    for position, sample in enumerate(model_samples):
        if sample.get("assignment_variables") != len(expected_builder.x):
            raise ValueError("model samples have an invalid assignment variable count")
        if sample.get("model_variables_total") != base_variables:
            raise ValueError("model samples have an invalid total variable count")
        if sample.get("model_constraints_total") != base_constraints + position:
            raise ValueError("model samples have an invalid constraint count")
        boolean_variables = sample.get("model_boolean_variables")
        integer_variables = sample.get("model_integer_variables")
        if (
            boolean_variables != compiled_counts.model_boolean_variables
            or integer_variables != compiled_counts.model_integer_variables
        ):
            raise ValueError("model samples have invalid boolean or integer variable counts")
        for key, expected in (
            ("base_model_variables_total", expected_base.model_variables_total),
            ("base_model_boolean_variables", expected_base.model_boolean_variables),
            ("base_model_integer_variables", expected_base.model_integer_variables),
            ("base_model_constraints_total", expected_base.model_constraints_total),
        ):
            if sample.get(key) != expected:
                raise ValueError(f"model samples have an invalid {key}")
        raw_deltas = sample.get("template_deltas")
        if not isinstance(raw_deltas, list) or raw_deltas != expected_deltas:
            raise ValueError("model samples have invalid per-template deltas")

    initial_sample = model_samples[0]
    for stats_key in (
        "assignment_variables",
        "model_variables_total",
        "model_boolean_variables",
        "model_integer_variables",
        "model_constraints_total",
    ):
        if stats.get(stats_key) != initial_sample.get(stats_key):
            raise ValueError(f"engine stats {stats_key} differs from the compiled model sample")

    validate_objective_observations(run, solver_calls)
    if "objective_observation_schema_version" in run or "initial_hint_validation_time_s" in stats:
        hint_time = stats.get("initial_hint_validation_time_s")
        if (
            isinstance(hint_time, bool)
            or not isinstance(hint_time, int | float)
            or not isfinite(hint_time)
            or hint_time < 0
        ):
            raise ValueError("initial hint validation time must be finite and non-negative")
        if run.get("hint_mode") != "certified_witness" and hint_time != 0:
            raise ValueError("initial hint validation time must be zero without a witness hint")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--search-seed", required=True, type=int)
    parser.add_argument("--workers", required=True, type=int)
    parser.add_argument("--time-limit", required=True, type=float)
    parser.add_argument("--out", required=True, type=Path)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    input_bundle = json.loads(args.input.read_text(encoding="utf-8"))
    if not isinstance(input_bundle, Mapping):
        raise ValueError("benchmark input file must contain an object")
    problem = _identified_problem(input_bundle)
    options = SolveOptions(
        time_limit_s=args.time_limit,
        workers=args.workers,
        seed=args.search_seed,
        diagnose=False,
        capture_trace=True,
    )
    result = solve(problem, options)
    bundle = build_run_bundle(
        input_bundle,
        result,
        options,
        source_commit=args.source_commit,
    )
    validate_run_bundle(input_bundle, bundle)
    args.out.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
