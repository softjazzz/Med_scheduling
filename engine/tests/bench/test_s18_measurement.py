"""The measurement batch is a frozen observation protocol, not arm selection."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_measurement import measurement_specs  # noqa: E402


def test_measurement_registration_fixes_order_seeds_and_controls():
    specs = measurement_specs()
    assert len(specs) == 30
    assert len({spec.trial_id for spec in specs}) == 30
    for index, spec in enumerate(specs):
        staff = (50, 100, 200)[index // 10]
        assert spec.input_bundle["case_id"] == f"s18-pressure-{staff}-seed-0"
        assert spec.input_bundle["data_seed"] == 0
        assert spec.search_seed == index % 10
        assert spec.time_limit_s == (30 if staff == 50 else 60)
        assert spec.workers == 8
        assert spec.hint_mode == "current_assignment"
        assert spec.budget_strategy == "current"
        assert spec.optimized_rule_ids is None
        assert spec.initial_hint is None
        assert spec.repetition == 0
        assert not spec.diagnostic_only


def test_measurement_registration_requires_v2_observations_in_both_trial_paths():
    for spec in measurement_specs():
        identity = spec.identity(source_commit="a" * 40)
        assert (
            identity["required_objective_observation_schema_version"] == "nsched-s18-objectives/v2"
        )


def test_new_measurement_directory_is_registered_and_cannot_be_restarted(tmp_path):
    from s18_measurement import initialize_measurement_directory

    manifest = initialize_measurement_directory(tmp_path / "batch", source_commit="a" * 40)
    assert manifest["completion_status"] == "incomplete"
    assert len(manifest["registered_trials"]) == 30
    assert manifest["count_inputs"] == [
        {"staff": staff, "data_seed": seed}
        for staff, seed in ((200, 0), (100, 0), (50, 0), (200, 1), (200, 2), (200, 3), (200, 4))
    ]
    raw = (tmp_path / "batch" / "manifest.json").read_bytes()
    assert b"\r\n" not in raw
    with pytest.raises(ValueError, match="existing"):
        initialize_measurement_directory(tmp_path / "batch", source_commit="a" * 40)
    assert (tmp_path / "batch" / "manifest.json").read_bytes() == raw


def test_measurement_validator_rejects_changed_registration_and_false_completion(tmp_path):
    from s18_measurement import (
        initialize_measurement_directory,
        validate_measurement_directory,
    )

    batch = tmp_path / "batch"
    manifest = initialize_measurement_directory(batch, source_commit="a" * 40)
    validate_measurement_directory(batch)
    manifest["registered_trials"][0]["time_limit_s"] = 300
    path = batch / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="registration"):
        validate_measurement_directory(batch)
    manifest["registered_trials"][0]["time_limit_s"] = 30.0
    manifest["completion_status"] = "complete"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="complete"):
        validate_measurement_directory(batch)


def test_measurement_validator_rejects_changed_artifact_bytes(tmp_path):
    from s18_measurement import (
        initialize_measurement_directory,
        validate_measurement_directory,
    )

    batch = tmp_path / "batch"
    manifest = initialize_measurement_directory(batch, source_commit="a" * 40)
    (batch / "m2-search-0.json").write_text("{}", encoding="utf-8")
    manifest["files"] = {"m2-search-0.json": "sha256:" + "0" * 64}
    (batch / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="hash"):
        validate_measurement_directory(batch)


@pytest.mark.parametrize("seconds", [10.0, 1e-9])
def test_measurement_trial_writer_preserves_success_and_failure_and_refuses_rerun(
    tmp_path, seconds
):
    from s18_cases import ci_pressure_input_bundle
    from s18_experiment import TrialSpec, validate_trial
    from s18_measurement import record_measurement_trial

    spec = TrialSpec(
        trial_id="ci-record",
        factor="baseline",
        arm_id="baseline",
        baseline_arm_id="baseline",
        input_bundle=ci_pressure_input_bundle(),
        search_seed=0,
        workers=1,
        time_limit_s=seconds,
        repetition=0,
        required_objective_observation_schema_version="nsched-s18-objectives/v2",
    )
    row = record_measurement_trial(spec, tmp_path, source_commit="a" * 40)
    path = tmp_path / row["file"]
    raw = path.read_bytes()
    assert b"\r\n" not in raw
    artifact = json.loads(raw)
    validate_trial(spec, artifact)
    assert artifact["publishable"] is (seconds == 10)
    assert row["status"] == artifact["status"]
    with pytest.raises(ValueError, match="existing"):
        record_measurement_trial(spec, tmp_path, source_commit="a" * 40)
    assert path.read_bytes() == raw


def test_measurement_validator_rejects_a_rehashed_fabricated_trial(tmp_path):
    import hashlib

    from s18_measurement import initialize_measurement_directory, validate_measurement_directory

    batch = tmp_path / "batch"
    manifest = initialize_measurement_directory(batch, source_commit="a" * 40)
    path = batch / "m2-search-0.json"
    path.write_text("{}", encoding="utf-8")
    manifest["files"][path.name] = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    manifest["trial_results"] = [
        {
            "trial_id": "m2-search-0",
            "file": path.name,
            "status": "optimal",
            "publishable": True,
        }
    ]
    (batch / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="schema|trial"):
        validate_measurement_directory(batch)


def test_measurement_batch_rejects_unbound_source_before_creating_artifacts(tmp_path):
    from s18_measurement import run_measurement_batch

    target = tmp_path / "never-started"
    with pytest.raises(ValueError, match="source commit"):
        run_measurement_batch(target, source_commit="0" * 40)
    assert not target.exists()


def test_measurement_validator_rejects_count_records_before_registered_trials(tmp_path):
    from s18_measurement import initialize_measurement_directory, validate_measurement_directory

    batch = tmp_path / "batch"
    manifest = initialize_measurement_directory(batch, source_commit="a" * 40)
    manifest["count_results"] = [
        {
            "staff": 200,
            "data_seed": 0,
            "status": "not_run",
            "file": None,
            "reason": "count_total_deadline",
        }
    ]
    (batch / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="count"):
        validate_measurement_directory(batch)


def test_measurement_validator_rejects_unregistered_hashed_files(tmp_path):
    import hashlib

    from s18_measurement import initialize_measurement_directory, validate_measurement_directory

    batch = tmp_path / "batch"
    manifest = initialize_measurement_directory(batch, source_commit="a" * 40)
    path = batch / "unregistered.json"
    path.write_text("{}", encoding="utf-8")
    manifest["files"][path.name] = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    (batch / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="unregistered"):
        validate_measurement_directory(batch)


def test_checkpoint_cannot_resign_changed_registered_artifact(tmp_path):
    from s18_input import scaled_pressure_input_bundle
    from s18_measurement import checkpoint_measurement_directory, initialize_measurement_directory

    batch = tmp_path / "batch"
    manifest = initialize_measurement_directory(batch, source_commit="a" * 40)
    path = batch / "input-50-seed-0.json"
    path.write_text(json.dumps(scaled_pressure_input_bundle(50, 0)), encoding="utf-8")
    checkpoint_measurement_directory(batch, manifest)
    original_manifest = (batch / "manifest.json").read_bytes()
    # Still identical parsed data, but original bytes must remain immutable.
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="immutable|changed"):
        checkpoint_measurement_directory(batch, manifest)
    assert (batch / "manifest.json").read_bytes() == original_manifest


def test_measurement_deadline_skip_requires_elapsed_deadline_evidence(tmp_path):
    from s18_measurement import initialize_measurement_directory, validate_measurement_directory

    batch = tmp_path / "batch"
    manifest = initialize_measurement_directory(batch, source_commit="a" * 40)
    manifest["count_results"] = [
        {
            "staff": 200,
            "data_seed": 0,
            "status": "not_run",
            "file": None,
            "reason": "count_total_deadline",
        }
    ]
    manifest["count_elapsed_s"] = 0.0
    (batch / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="deadline evidence"):
        validate_measurement_directory(batch)


def test_checkpoint_only_allows_active_incomplete_count_progress_to_change(tmp_path):
    from s18_measurement import checkpoint_measurement_directory, initialize_measurement_directory

    batch = tmp_path / "batch"
    manifest = initialize_measurement_directory(batch, source_commit="a" * 40)
    path = batch / "count-200-seed-0.json"
    manifest["count_results"] = [{"file": path.name, "status": "incomplete"}]
    path.write_text('{"completion_status":"incomplete"}', encoding="utf-8")
    checkpoint_measurement_directory(batch, manifest, progress_file=path.name)
    first = manifest["files"][path.name]
    path.write_text('{"completion_status":"complete"}', encoding="utf-8")
    checkpoint_measurement_directory(batch, manifest, progress_file=path.name)
    assert manifest["files"][path.name] != first
    manifest["count_results"][0]["status"] = "complete"
    checkpoint_measurement_directory(batch, manifest)
    with pytest.raises(ValueError, match="active incomplete"):
        checkpoint_measurement_directory(batch, manifest, progress_file=path.name)
