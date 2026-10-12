"""S18 stage-4 experiment matrix contracts."""

import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_cases import ci_pressure_input_bundle  # noqa: E402
from s18_experiment import (  # noqa: E402
    MATRIX_DATA_SEEDS,
    MATRIX_SEARCH_SEEDS,
    SCREEN_REPETITIONS,
    TrialSpec,
    build_experiment_manifest,
    run_trial,
    select_for_matrix,
    validate_trial,
)


def test_registered_screening_and_matrix_dimensions() -> None:
    assert SCREEN_REPETITIONS == 3
    assert range(5) == MATRIX_DATA_SEEDS
    assert range(5) == MATRIX_SEARCH_SEEDS


def _spec(**overrides) -> TrialSpec:
    values = {
        "trial_id": "baseline-r0",
        "factor": "baseline",
        "arm_id": "baseline",
        "baseline_arm_id": "baseline",
        "input_bundle": ci_pressure_input_bundle(),
        "search_seed": 0,
        "workers": 1,
        "time_limit_s": 10.0,
        "repetition": 0,
    }
    values.update(overrides)
    return TrialSpec(**values)


def test_trial_identity_binds_every_pre_registered_control() -> None:
    record = _spec().identity(source_commit="a" * 40)

    assert set(record) >= {
        "source_commit",
        "factor",
        "arm_id",
        "baseline_arm_id",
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
    }


@pytest.mark.parametrize("status", ["infeasible", "unknown", "error"])
def test_nonpublishable_trial_statuses_keep_telemetry_without_quality(status: str) -> None:
    spec = _spec()
    artifact = {
        "schema_version": "nsched-s18-trial/v1",
        "spec": spec.identity(source_commit="b" * 40),
        "status": status,
        "publishable": False,
        "telemetry": {
            "engine_stats": {"stats_schema_version": "nsched-solve-stats/v3"},
            "solver_calls": [],
            "message": f"synthetic {status}",
            "summary": f"synthetic {status}",
        },
    }

    validate_trial(spec, artifact)
    assert "run_bundle" not in artifact
    assert "quality" not in artifact
    assert "roster" not in artifact


def test_publishable_trial_uses_a_strict_compact_run_bundle() -> None:
    spec = _spec()
    artifact = run_trial(spec, source_commit="c" * 40)

    assert artifact["status"] in {"feasible", "time_limit", "optimal"}
    assert artifact["publishable"] is True
    assert artifact["run_bundle"]["schema_version"] == "nsched-s18-run/v2"
    validate_trial(spec, artifact)

    wrong_spec = _spec(
        trial_id="high-first-r0",
        factor="budget",
        arm_id="high-first",
        budget_strategy="high_first",
    )
    falsely_relabeled = deepcopy(artifact)
    falsely_relabeled["spec"] = wrong_spec.identity(source_commit="c" * 40)
    with pytest.raises(ValueError, match="control"):
        validate_trial(wrong_spec, falsely_relabeled)


def test_manifest_binds_artifact_hash_and_rejects_two_changed_factors(tmp_path: Path) -> None:
    baseline = _spec()
    budget = _spec(
        trial_id="high-first-r0",
        factor="budget",
        arm_id="high-first",
        budget_strategy="high_first",
    )
    two_changes = _spec(
        trial_id="misdeclared-r0",
        factor="budget",
        arm_id="misdeclared",
        budget_strategy="high_first",
        hint_mode="none",
    )
    specs = [baseline, budget, two_changes]
    paths = []
    for spec in specs:
        artifact = run_trial(spec, source_commit="d" * 40)
        path = tmp_path / f"{spec.trial_id}.json"
        path.write_text(json.dumps(artifact), encoding="utf-8")
        paths.append(path)

    manifest = build_experiment_manifest(specs[:2], paths[:2])
    assert [row["arm_id"] for row in manifest["trials"]] == ["baseline", "high-first"]
    assert all(row["artifact_sha256"].startswith("sha256:") for row in manifest["trials"])

    with pytest.raises(ValueError, match="declared factor"):
        build_experiment_manifest([baseline, two_changes], [paths[0], paths[2]])


def _trial_rows(
    arm_id: str,
    *,
    vector: tuple[int, int, int] = (10, 5, 1),
    gap: int = 4,
    first: float = 10.0,
    status: str = "time_limit",
    factor: str = "budget",
    diagnostic_only: bool = False,
) -> list[dict]:
    return [
        {
            "factor": factor,
            "arm_id": arm_id,
            "baseline_arm_id": "baseline",
            "repetition": repetition,
            "status": status,
            "publishable": status in {"feasible", "time_limit", "optimal"},
            "diagnostic_only": diagnostic_only,
            "metrics": {
                "objective_vector": {
                    "high": vector[0],
                    "normal": vector[1],
                    "low": vector[2],
                },
                "high_gap": gap,
                "first_feasible_time_s": first,
            },
        }
        for repetition in range(3)
    ]


def test_matrix_selection_uses_all_repeats_and_never_single_best_run() -> None:
    baseline = _trial_rows("baseline")
    improved = _trial_rows("improved", vector=(9, 5, 1), gap=3)
    one_failed = _trial_rows("one-failed", vector=(9, 5, 1), gap=3)
    one_failed[-1]["status"] = "unknown"
    one_failed[-1]["publishable"] = False
    quality_worse = _trial_rows("faster-worse", vector=(11, 5, 1), first=5.0)
    diagnostic = _trial_rows(
        "diagnostic", vector=(1, 1, 1), factor="objective", diagnostic_only=True
    )

    selected = select_for_matrix(
        {
            "schema_version": "nsched-s18-experiment/v1",
            "trials": [
                *baseline,
                *improved,
                *one_failed,
                *quality_worse,
                *diagnostic,
            ],
        }
    )

    assert selected == ("improved",)


def test_matrix_selection_admits_at_most_two_strategies() -> None:
    trials = _trial_rows("baseline")
    for arm_id, high in (("a", 7), ("b", 8), ("c", 9)):
        trials.extend(_trial_rows(arm_id, vector=(high, 5, 1), gap=high - 6))

    selected = select_for_matrix({"schema_version": "nsched-s18-experiment/v1", "trials": trials})

    assert len(selected) == 2
    assert selected == ("a", "b")
