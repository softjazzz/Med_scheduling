"""Spike registration, real end-to-end run on the 30-person protocol, and tamper rejection."""

import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools/bench"))

import s18_spike  # noqa: E402
from s18_spike import (  # noqa: E402
    ci_protocol,
    registered_protocol,
    run_spike,
    validate_spike_directory,
)


def test_registered_protocol_is_the_revision_one_task_book():
    protocol = registered_protocol()
    order = [(spec.trial_id, spec.time_limit_s, spec.workers) for spec in protocol.e2_specs()]
    assert order == [
        *(
            (f"e2-{role}-s{seed}-t{seconds}", float(seconds), 8)
            for seed in range(3)
            for role in ("P", "B")
            for seconds in (60, 300)
        ),
        ("e2-P-s0-t1200", 1200.0, 8),
    ]
    assert protocol.e3 == (
        ("L-a", "P", 0),
        ("L-a", "B", 0),
        ("L-a", "P", 1),
        ("L-a", "B", 1),
        ("L-a", "P", 2),
        ("L-a", "B", 2),
        ("L-b", "P", 0),
        ("L-b", "B", 0),
    )
    assert protocol.e3_seconds == 120.0
    assert protocol.inputs["P"]["case_id"] == "s18-pressure-200-seed-0"
    assert protocol.inputs["B"]["case_id"] == "s18-balanced-200-seed-0"
    registration = protocol.registration("b" * 40)
    assert all(item["feasibility_budget"] == "tier_share" for item in registration["e2_trials"])
    assert all(item["hint_mode"] == "current_assignment" for item in registration["e2_trials"])


@pytest.fixture(scope="module")
def ci_run(tmp_path_factory):
    out = tmp_path_factory.mktemp("spike") / "run"
    patch = pytest.MonkeyPatch()
    patch.setattr(s18_spike, "_verify_execution_source", lambda commit: None)
    try:
        manifest = run_spike(out, source_commit="a" * 40, protocol=ci_protocol())
    finally:
        patch.undo()
    return out, manifest


def test_ci_protocol_runs_end_to_end_and_revalidates(ci_run, monkeypatch):
    out, manifest = ci_run
    monkeypatch.setattr(s18_spike, "_verify_execution_source", lambda commit: None)
    assert manifest["completion_status"] == "complete"
    assert [row["trial_id"] for row in manifest["e2_results"]] == ["e2-P-s0-t2", "e2-B-s0-t2"]
    assert [row["trial_id"] for row in manifest["e3_results"]] == [
        "e3-P-L-a-s0",
        "e3-B-L-a-s0",
        "e3-P-L-b-s0",
    ]
    assert all(row["rescore_file"] for row in manifest["e3_results"])
    assert validate_spike_directory(out)["completion_status"] == "complete"
    with pytest.raises(ValueError, match="restarted"):
        run_spike(out, source_commit="a" * 40, protocol=ci_protocol())


def _copy(source: Path, tmp_path: Path) -> Path:
    target = tmp_path / "copy"
    target.mkdir()
    for path in source.iterdir():
        (target / path.name).write_bytes(path.read_bytes())
    return target


def _rewrite(out: Path, name: str, edit) -> None:
    path = out / name
    value = json.loads(path.read_text(encoding="utf-8"))
    edit(value)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    manifest_path = out / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if name in manifest["files"]:
        manifest["files"][name] = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", "utf-8")


def _break_quality(artifact):
    artifact["run_bundle"]["final_quality"]["workload"]["hours"]["measure_minutes"] += 1


def _break_rescore(rescore):
    rescore["soft_measures"]["hours"] += 480


def _break_plan(plan):
    first = sorted(plan["targets"])[0]
    plan["targets"][first]["work_days"] += 1


def _swap_e2(manifest):
    manifest["e2_results"].reverse()


def _extra_file(manifest):
    manifest["files"]["notes.json"] = "sha256:" + "0" * 64


@pytest.mark.parametrize(
    ("name", "edit"),
    [
        ("e2-P-s0-t2.json", _break_quality),
        ("e3-P-L-a-s0-rescore.json", _break_rescore),
        ("e3-plan-P.json", _break_plan),
        ("manifest.json", _swap_e2),
        ("manifest.json", _extra_file),
    ],
)
def test_validator_rejects_rehashed_tampering(ci_run, tmp_path, name, edit):
    out = _copy(ci_run[0], tmp_path)
    _rewrite(out, name, edit)
    with pytest.raises(ValueError):
        validate_spike_directory(out)


@pytest.mark.parametrize(
    "change", ["extra_file", "extra_directory", "missing_hash", "missing_input_and_hash"]
)
def test_validator_requires_a_closed_artifact_set(ci_run, tmp_path, change):
    out = _copy(ci_run[0], tmp_path)
    if change == "extra_file":
        (out / "notes.json").write_text("{}", encoding="utf-8")
    elif change == "extra_directory":
        (out / "unregistered").mkdir()
    else:
        _rewrite(out, "manifest.json", lambda value: value["files"].pop("input-P.json"))
        if change == "missing_input_and_hash":
            (out / "input-P.json").unlink()
    with pytest.raises(ValueError, match="artifact|registered"):
        validate_spike_directory(out)


def _phase_one_prefix(ci_run, tmp_path):
    out = _copy(ci_run[0], tmp_path)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    for name in list(manifest["files"]):
        if name.startswith("e3-") and name not in {"e3-plan-B.json", "e3-variant-B-L-a.json"}:
            (out / name).unlink()
            del manifest["files"][name]
    manifest["completion_status"] = "incomplete"
    manifest["e3_plans"] = {"B": manifest["e3_plans"]["B"]}
    manifest["e3_results"] = []
    (out / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return out


def test_validator_accepts_a_real_incomplete_phase_one_prefix(ci_run, tmp_path):
    out = _phase_one_prefix(ci_run, tmp_path)
    assert validate_spike_directory(out)["completion_status"] == "incomplete"


@pytest.mark.parametrize(
    ("key", "value"),
    [("workers", 2), ("search_seed", 1), ("per_call_time_limit_s", 20), ("total_time_limit_s", 20)],
)
def test_validator_binds_phase_one_parameters_to_registration(ci_run, tmp_path, key, value):
    out = _phase_one_prefix(ci_run, tmp_path)

    def change(plan):
        plan["parameters"][key] = value
        if key in {"workers", "search_seed"}:
            for result in [*plan["lower_bounds"].values(), plan["capped_high"]]:
                result["parameters"][key] = value

    _rewrite(out, "e3-plan-B.json", change)
    with pytest.raises(ValueError, match="parameters|workers"):
        validate_spike_directory(out)


@pytest.mark.parametrize("source", ["ci_success", "frozen_unknown"])
def test_validator_binds_every_e3_outcome_to_the_manifest_commit(ci_run, tmp_path, source):
    original = ci_run[0] if source == "ci_success" else ROOT / "docs/results/s18-spike-2026-10-24"
    out = _copy(original, tmp_path)

    def change(artifact):
        assert artifact["publishable"] is (source == "ci_success")
        artifact["spec"]["source_commit"] = "b" * 40
        if artifact["publishable"]:
            artifact["run_bundle"]["run"]["source_commit"] = "b" * 40

    _rewrite(out, "e3-P-L-a-s0.json", change)
    with pytest.raises(ValueError, match="commit"):
        validate_spike_directory(out)


def test_validator_rejects_registered_artifacts_beyond_recorded_progress(ci_run, tmp_path):
    out = _phase_one_prefix(ci_run, tmp_path)
    name = "e3-B-L-a-s0.json"
    raw = (ci_run[0] / name).read_bytes()
    (out / name).write_bytes(raw)
    _rewrite(
        out,
        "manifest.json",
        lambda value: value["files"].update({name: "sha256:" + hashlib.sha256(raw).hexdigest()}),
    )
    with pytest.raises(ValueError, match="progress|artifacts"):
        validate_spike_directory(out)
