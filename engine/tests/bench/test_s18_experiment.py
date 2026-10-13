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
    ci_mechanism_specs,
    run_ci_mechanism,
    run_trial,
    screening_specs,
    select_for_matrix,
    validate_trial,
    write_trial_artifact,
)
from s18_variants import variant_input_bundle  # noqa: E402


def test_registered_screening_and_matrix_dimensions() -> None:
    assert SCREEN_REPETITIONS == 3
    assert range(5) == MATRIX_DATA_SEEDS
    assert range(5) == MATRIX_SEARCH_SEEDS


def test_ci_mechanism_specs_cover_each_registered_single_variable_path() -> None:
    specs = ci_mechanism_specs()

    assert [spec.arm_id for spec in specs] == [
        "budget-current",
        "budget-high-first",
        "hint-none",
        "hint-current-assignment",
        "hint-certified-witness",
        "objective-full",
        "objective-workload",
        "objective-fairness",
    ]
    assert all(spec.workers == 1 for spec in specs)
    assert all(spec.time_limit_s == 10 for spec in specs)
    assert all(spec.search_seed == 0 and spec.repetition == 0 for spec in specs)
    certified = next(spec for spec in specs if spec.hint_mode == "certified_witness")
    assert certified.initial_hint is not None
    assert certified.hint_binding is not None
    assert certified.hint_binding["problem_fingerprint"] == certified.input_bundle["fingerprint"]


def test_ci_mechanism_run_recomputes_full_quality_and_hint_sources() -> None:
    bundle = run_ci_mechanism(source_commit="e" * 40)

    assert bundle["schema_version"] == "nsched-s18-ci-mechanism/v1"
    assert len(bundle["trials"]) == 8
    assert all(item["artifact"]["publishable"] is True for item in bundle["trials"])
    for item in bundle["trials"]:
        run_bundle = item["artifact"]["run_bundle"]
        assert all(snapshot["hard_violations"] == 0 for snapshot in run_bundle["snapshots"])
        assert set(run_bundle["final_quality"]["soft_consistency"]["checker_measures"]) == {
            "hours",
            "fair-shifts",
            "fair-weekends",
        }
    certified = next(
        item for item in bundle["trials"] if item["arm_id"] == "hint-certified-witness"
    )
    assert [
        call["hint_source"] for call in certified["artifact"]["run_bundle"]["solver_calls"]
    ] == ["certified_witness", "current_assignment"]


def test_frozen_ci_mechanism_artifact_is_bound_and_validated() -> None:
    path = ROOT / "docs" / "results" / "s18-stage4-ci-mechanism.json"
    bundle = json.loads(path.read_text(encoding="utf-8"))
    specs = {spec.arm_id: spec for spec in ci_mechanism_specs()}

    assert bundle["schema_version"] == "nsched-s18-ci-mechanism/v1"
    assert bundle["source_commit"] == "c2dd7d356ddee73f1c9b283bc1acd9a489981af0"
    assert [item["arm_id"] for item in bundle["trials"]] == list(specs)
    for item in bundle["trials"]:
        validate_trial(specs[item["arm_id"]], item["artifact"])
        assert item["artifact"]["status"] == "optimal"
        assert item["artifact"]["publishable"] is True
        assert all(
            snapshot["hard_violations"] == 0
            for snapshot in item["artifact"]["run_bundle"]["snapshots"]
        )


def test_frozen_screening_is_complete_hash_bound_and_records_zero_solver_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = json.loads(
        (ROOT / "docs" / "results" / "s18-pressure-200-seed-0.json").read_text(encoding="utf-8")
    )
    variants = {
        name: json.loads(
            (ROOT / "docs" / "results" / f"s18-pressure-200-seed-0-t13-{name}.json").read_text(
                encoding="utf-8"
            )
        )
        for name in ("monthly", "rolling", "combined")
    }
    specs = screening_specs(base, variants)
    paths = [Path("docs/results/s18-stage4-screening") / f"{spec.trial_id}.json" for spec in specs]
    manifest = json.loads(
        (ROOT / "docs" / "results" / "s18-stage4-screening-manifest.json").read_text(
            encoding="utf-8"
        )
    )

    monkeypatch.chdir(ROOT)
    rebuilt = build_experiment_manifest(specs, paths)

    assert manifest["trials"] == rebuilt["trials"]
    assert len(manifest["trials"]) == 24
    assert manifest["selected_for_matrix"] == []
    assert manifest["unavailable_arms"] == [
        {
            "arm_id": "hint-certified-witness",
            "status": "unavailable",
            "reason": "no same-input certified witness",
        }
    ]
    assert all(row["status"] == "unknown" for row in manifest["trials"])
    assert all(row["publishable"] is False for row in manifest["trials"])
    assert all(
        counts["status_counts"]["unknown"] == 3 and counts["publishable"] == 0
        for counts in manifest["summary"].values()
    )
    for path in paths:
        artifact = json.loads(path.read_text(encoding="utf-8"))
        assert artifact["telemetry"]["solver_calls"][0]["budget_s"] == 0.0
        assert artifact["telemetry"]["engine_stats"]["build_time_s"] > 60.0


def test_screening_specs_are_three_serial_repeats_of_each_registered_arm() -> None:
    base = json.loads(
        (ROOT / "docs" / "results" / "s18-pressure-200-seed-0.json").read_text(encoding="utf-8")
    )
    variants = {
        name: variant_input_bundle(base, name) for name in ("monthly", "rolling", "combined")
    }
    specs = screening_specs(base, variants)

    assert len(specs) == 24
    assert {spec.arm_id for spec in specs} == {
        "baseline",
        "budget-high-first",
        "hint-none",
        "objective-workload",
        "objective-fairness",
        "t13-monthly",
        "t13-rolling",
        "t13-combined",
    }
    for arm_id in {spec.arm_id for spec in specs}:
        arm = [spec for spec in specs if spec.arm_id == arm_id]
        assert [spec.repetition for spec in arm] == [0, 1, 2]
        assert all(spec.workers == 8 and spec.time_limit_s == 60 for spec in arm)
        assert all(spec.search_seed == 0 for spec in arm)
    assert all(spec.diagnostic_only for spec in specs if spec.factor in {"objective", "t13"})
    assert not any(spec.hint_mode == "certified_witness" for spec in specs)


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
def test_nonpublishable_trial_rejects_incomplete_telemetry_without_quality(status: str) -> None:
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

    with pytest.raises(ValueError, match="control"):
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


def test_trial_writer_validates_and_reuses_an_existing_artifact(tmp_path: Path) -> None:
    spec = _spec()
    path = tmp_path / "trial.json"

    first = write_trial_artifact(spec, path, source_commit="f" * 40)
    original = path.read_bytes()
    second = write_trial_artifact(spec, path, source_commit="f" * 40)

    assert second == first
    assert path.read_bytes() == original

    tampered = json.loads(path.read_text(encoding="utf-8"))
    tampered["spec"]["workers"] = 8
    path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ValueError, match="identity"):
        write_trial_artifact(spec, path, source_commit="f" * 40)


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
