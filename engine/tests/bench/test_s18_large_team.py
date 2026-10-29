"""Large-team tier validation: registration, Q1-Q5 judging, 30-person run, tampering."""

import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools/bench"))

import s18_large_team  # noqa: E402
from s18_input import scaled_pressure_input_bundle  # noqa: E402
from s18_large_team import (  # noqa: E402
    Thresholds,
    ci_protocol,
    judge,
    lower_high,
    registered_protocol,
    run_large_team,
    validate_large_team_directory,
)
from s18_spike_inputs import validate_balanced_variant  # noqa: E402

LIMITS = {"fair-nights": 3, "fair-weekends": 2}


def test_registered_protocol_is_the_task_book_section_two():
    protocol = registered_protocol()
    assert list(protocol.main) == ["B1", "B2", "B3", "B4", "B5"]
    assert list(protocol.control) == ["P1", "P2", "P3"]
    assert protocol.trials() == (
        *((f"B{data}", seed) for data in range(1, 6) for seed in range(3)),
        ("P1", 0),
        ("P2", 0),
        ("P3", 0),
    )
    for data in range(1, 6):
        base = scaled_pressure_input_bundle(200, data)
        validate_balanced_variant(base, protocol.main[f"B{data}"])
        assert protocol.control.get(f"P{data}", base) == base
    registration = protocol.registration("b" * 40)
    assert len(registration["trials"]) == 18
    assert all(item["time_limit_s"] == 300.0 for item in registration["trials"])
    assert all(item["workers"] == 8 for item in registration["trials"])
    assert all(item["feasibility_budget"] == "tier_share" for item in registration["trials"])
    assert all(item["hint_mode"] == "current_assignment" for item in registration["trials"])
    assert registration["spread_limits"] == LIMITS
    assert registration["thresholds"] == {
        "hours_gap_each": 2880,
        "hours_gap_median": 960,
        "high_gap_each": 600,
        "high_gap_median": 240,
        "engine_s": 310.0,
        "first_solution_s": 60.0,
    }


def _row(**overrides):
    row = {
        "status": "time_limit",
        "publishable": True,
        "hard_violations": 0,
        "hours_gap": 0,
        "high_gap": 60,
        "spreads": {"fair-nights": 1, "fair-weekends": 1},
        "engine_s": 200.0,
        "first_solution_s": 15.0,
    }
    return {**row, **overrides}


def _judge(main, control=()):
    return judge(main, list(control), spread_limits=LIMITS, thresholds=Thresholds())


def test_judge_passes_only_when_every_gate_holds():
    assert _judge([_row()] * 3, [_row(hours_gap=20000, high_gap=None)]) == {
        "Q1": True,
        "Q2": True,
        "Q3": True,
        "Q4": True,
        "Q5": True,
        "passed": True,
    }


@pytest.mark.parametrize(
    ("gate", "main", "control"),
    [
        ("Q1", [_row()], [_row(status="unknown", publishable=False)]),
        ("Q1", [_row(hard_violations=1)], []),
        ("Q2", [_row(hours_gap=2881)], []),
        ("Q2", [_row(hours_gap=961), _row(hours_gap=961), _row()], []),
        ("Q2", [_row(hours_gap=None)], []),
        ("Q3", [_row(high_gap=601)], []),
        ("Q3", [_row(high_gap=241), _row(high_gap=241), _row()], []),
        ("Q4", [_row(spreads={"fair-nights": 4, "fair-weekends": 1})], []),
        ("Q4", [_row(spreads={"fair-nights": 1, "fair-weekends": 3})], []),
        ("Q4", [_row(spreads={"fair-nights": 1})], []),
        ("Q5", [_row()], [_row(engine_s=310.5)]),
        ("Q5", [_row(first_solution_s=60.1)], []),
        ("Q5", [_row(first_solution_s=None)], []),
    ],
)
def test_judge_fails_the_named_gate(gate, main, control):
    result = _judge(main, control)
    assert result[gate] is False
    assert result["passed"] is False


def test_judge_boundaries_are_inclusive():
    rows = [
        _row(
            hours_gap=960,
            high_gap=240,
            spreads={"fair-nights": 3, "fair-weekends": 2},
            engine_s=310.0,
            first_solution_s=60.0,
        )
    ]
    assert _judge(rows)["passed"] is True
    assert _judge([])["passed"] is False


def test_lower_high_uses_proof_then_rounded_bound():
    assert lower_high({"lb_high": {"status": "OPTIMAL", "best_value": 60, "bound": 60.0}}) == 60
    assert lower_high({"lb_high": {"status": "FEASIBLE", "best_value": 90, "bound": 40.2}}) == 41
    assert lower_high({"lb_high": {"status": "UNKNOWN", "best_value": None, "bound": None}}) is None


@pytest.fixture(scope="module")
def ci_run(tmp_path_factory):
    out = tmp_path_factory.mktemp("large-team") / "run"
    patch = pytest.MonkeyPatch()
    patch.setattr(s18_large_team, "_verify_execution_source", lambda commit: None)
    try:
        manifest = run_large_team(out, source_commit="a" * 40, protocol=ci_protocol())
    finally:
        patch.undo()
    return out, manifest


def test_ci_protocol_runs_end_to_end_and_revalidates(ci_run, monkeypatch):
    out, manifest = ci_run
    monkeypatch.setattr(s18_large_team, "_verify_execution_source", lambda commit: None)
    assert manifest["completion_status"] == "complete"
    assert [row["trial_id"] for row in manifest["results"]] == [
        "lt-B1-s0",
        "lt-B1-s1",
        "lt-P1-s0",
    ]
    assert set(manifest["bounds"]) == {"B1"}
    assert set(manifest["judgement"]) == {"Q1", "Q2", "Q3", "Q4", "Q5", "passed"}
    assert all(row["hard_violations"] == 0 for row in manifest["results"])
    assert validate_large_team_directory(out)["completion_status"] == "complete"
    with pytest.raises(ValueError, match="restarted"):
        run_large_team(out, source_commit="a" * 40, protocol=ci_protocol())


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


def _break_roster_metric(manifest):
    manifest["results"][0]["hours_gap"] = -1


def _flip_judgement(manifest):
    manifest["judgement"]["passed"] = not manifest["judgement"]["passed"]


def _loosen_threshold(manifest):
    manifest["thresholds"]["hours_gap_each"] = 10**9


def _break_bound(bound):
    bound["lb_high"]["best_value"] = -5


def _extra_file(manifest):
    manifest["files"]["notes.json"] = "sha256:" + "0" * 64


@pytest.mark.parametrize(
    ("name", "edit"),
    [
        ("manifest.json", _break_roster_metric),
        ("manifest.json", _flip_judgement),
        ("manifest.json", _loosen_threshold),
        ("bound-B1.json", _break_bound),
        ("manifest.json", _extra_file),
    ],
)
def test_validator_rejects_rehashed_tampering(ci_run, tmp_path, name, edit):
    out = _copy(ci_run[0], tmp_path)
    _rewrite(out, name, edit)
    with pytest.raises(ValueError):
        validate_large_team_directory(out)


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
        _rewrite(out, "manifest.json", lambda value: value["files"].pop("input-B1.json"))
        if change == "missing_input_and_hash":
            (out / "input-B1.json").unlink()
    with pytest.raises(ValueError, match="artifact|registered"):
        validate_large_team_directory(out)


@pytest.mark.parametrize(
    ("key", "value"),
    [("workers", 2), ("search_seed", 1), ("per_call_time_limit_s", 20), ("total_time_limit_s", 20)],
)
def test_validator_binds_bound_parameters_to_registration(ci_run, tmp_path, key, value):
    out = _copy(ci_run[0], tmp_path)

    def change(bound):
        bound["parameters"][key] = value
        if key in {"workers", "search_seed"}:
            bound["lb_high"]["parameters"][key] = value

    _rewrite(out, "bound-B1.json", change)
    with pytest.raises(ValueError, match="parameters"):
        validate_large_team_directory(out)


def _bound_prefix(ci_run, tmp_path):
    out = _copy(ci_run[0], tmp_path)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    for name in list(manifest["files"]):
        if name.startswith("lt-"):
            (out / name).unlink()
            del manifest["files"][name]
    manifest["completion_status"] = "incomplete"
    manifest["results"] = []
    manifest["judgement"] = None
    (out / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return out


def test_validator_accepts_a_real_incomplete_bound_prefix(ci_run, tmp_path):
    out = _bound_prefix(ci_run, tmp_path)
    assert validate_large_team_directory(out)["completion_status"] == "incomplete"


def test_validator_rejects_registered_artifacts_beyond_recorded_progress(ci_run, tmp_path):
    out = _bound_prefix(ci_run, tmp_path)
    name = "lt-B1-s0.json"
    raw = (ci_run[0] / name).read_bytes()
    (out / name).write_bytes(raw)
    _rewrite(
        out,
        "manifest.json",
        lambda value: value["files"].update({name: "sha256:" + hashlib.sha256(raw).hexdigest()}),
    )
    with pytest.raises(ValueError, match="progress|artifacts"):
        validate_large_team_directory(out)
