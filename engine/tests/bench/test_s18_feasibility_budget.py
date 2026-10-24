"""Budget controls survive public trial/run serialization and reject tampering."""

import sys
import time
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools/bench"))

from s18_cases import ci_pressure_input_bundle  # noqa: E402
from s18_experiment import TrialSpec, run_trial, validate_trial  # noqa: E402


@pytest.mark.parametrize("failure", [False, True])
def test_registered_mode_is_required_in_identity_and_success_or_failure_evidence(
    monkeypatch, failure
):
    monkeypatch.setattr(time, "monotonic", lambda: 100.0)
    spec = TrialSpec(
        trial_id="budget-control",
        factor="baseline",
        arm_id="remaining",
        baseline_arm_id="remaining",
        input_bundle=ci_pressure_input_bundle(),
        search_seed=0,
        workers=1,
        time_limit_s=0 if failure else 5,
        repetition=0,
        feasibility_budget="remaining",
    )
    artifact = run_trial(spec, source_commit="a" * 40)
    assert artifact["publishable"] is not failure
    assert artifact["spec"]["feasibility_budget"] == "remaining"
    evidence = artifact["telemetry"] if failure else artifact["run_bundle"]["run"]
    assert evidence["feasibility_budget"] == "remaining"
    for replacement in ("tier_share", None):
        bad = deepcopy(artifact)
        target = bad["telemetry"] if failure else bad["run_bundle"]["run"]
        if replacement is None:
            del target["feasibility_budget"]
        else:
            target["feasibility_budget"] = replacement
        with pytest.raises(ValueError):
            validate_trial(spec, bad)
    bad = deepcopy(artifact)
    data = bad["telemetry"] if failure else bad["run_bundle"]
    data["solver_calls"][0]["budget_s"] += 0.25
    with pytest.raises(ValueError):
        validate_trial(spec, bad)


def test_f_registration_uses_all_seeds_abba_and_registered_modes():
    from s18_feasibility_budget import feasibility_specs

    specs = feasibility_specs()
    assert len(specs) == 30
    assert len({s.trial_id for s in specs}) == 30
    for seed in range(10):
        pair = specs[2 * seed : 2 * seed + 2]
        assert [s.search_seed for s in pair] == [seed, seed]
        modes = ["tier_share", "remaining"] if seed % 2 == 0 else ["remaining", "tier_share"]
        assert [s.feasibility_budget for s in pair] == modes
        assert all(s.time_limit_s == 60 and s.workers == 8 for s in pair)
    assert [s.search_seed for s in specs[20:]] == [0, 1, 2, 3, 4] * 2
    assert [s.time_limit_s for s in specs[20:]] == [30] * 5 + [60] * 5
    assert all(s.feasibility_budget == "remaining" for s in specs[20:])


def test_f_directory_rejects_restart_and_false_completion(tmp_path):
    from s18_feasibility_budget import initialize_directory, validate_directory

    path = tmp_path / "batch"
    manifest = initialize_directory(path, "a" * 40)
    assert validate_directory(path)["completion_status"] == "incomplete"
    with pytest.raises(ValueError):
        initialize_directory(path, "a" * 40)
    import json

    manifest["completion_status"] = "complete"
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError):
        validate_directory(path)
