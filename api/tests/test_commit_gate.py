"""Tiered commit gate: mode rules, recorded check scope, and the post-check freeze."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools" / "dev"))

from commit_gate import scope_trailer, validate, verify_frozen, with_scope  # noqa: E402

REPO = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "distribution, exit_code", [(None, 0), ("DSH-Ubuntu-D", 0), ("DSH-Ubuntu-D", 9)]
)
def test_full_check_preserves_steps_and_passes_the_selected_wsl_distribution(
    tmp_path: Path, distribution: str | None, exit_code: int
) -> None:
    """S25 AC-07: exercise the public PS runner; substitute external commands only."""
    if sys.platform != "win32":
        pytest.skip("Windows PowerShell check runner requires Windows")
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if shell is None:
        pytest.skip("Windows PowerShell check runner requires PowerShell")
    trace = tmp_path / "calls.jsonl"
    script = tmp_path / "check-boundary.ps1"
    quoted_trace = str(trace).replace("'", "''")
    quoted_check = str(REPO / "tools" / "check.ps1").replace("'", "''")
    script.write_text(
        "$ErrorActionPreference='Stop'\n"
        f"$global:TracePath='{quoted_trace}'\n"
        "function Record-Call($Tool, $Values) {\n"
        "  @{tool=$Tool; values=@($Values)} | ConvertTo-Json -Compress "
        "| Add-Content -LiteralPath $global:TracePath\n"
        "  $global:LASTEXITCODE=0\n}\n"
        "function uv { Record-Call 'uv' $args }\n"
        "function npx { Record-Call 'npx' $args }\n"
        "function node { Record-Call 'node' $args }\n"
        "function wsl { Record-Call 'wsl' $args; "
        f"$global:LASTEXITCODE={exit_code} }}\n"
        f"& '{quoted_check}'\n",
        encoding="utf-8-sig",
    )
    env = {key: value for key, value in os.environ.items() if not key.startswith(("NSCHED_", "PG"))}
    if distribution is not None:
        env["NSCHED_WSL_DISTRO"] = distribution
    result = subprocess.run(
        [shell, "-NoProfile", "-File", str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=30,
    )
    calls = [
        json.loads(line.lstrip("\ufeff"))
        for line in trace.read_text(encoding="utf-8-sig").splitlines()
    ]
    assert [call["tool"] for call in calls] == ["uv"] * 8 + ["npx"] * 3 + ["node", "wsl"]
    assert [call["values"] for call in calls if call["tool"] == "uv"] == [
        ["run", "ruff", "check", ".", "../tools"],
        ["run", "ruff", "format", "--check", ".", "../tools"],
        ["run", "pyright"],
        ["run", "pytest"],
        ["run", "ruff", "check", ".", "../tools/dev"],
        ["run", "ruff", "format", "--check", ".", "../tools/dev"],
        ["run", "pyright"],
        ["run", "pytest"],
    ]
    # PowerShell consumes '--' when the external boundary is a shell function.
    assert calls[-1]["values"][:4] == ["-d", distribution or "DSH-Ubuntu", "bash", "-l"]
    assert calls[-1]["values"][-1].endswith("/harness/check.sh")
    assert (result.returncode == 0) is (exit_code == 0), result.stdout + result.stderr
    assert ("All checks passed." in result.stdout) is (exit_code == 0)


def test_full_mode_accepts_any_change() -> None:
    assert validate("full", ["api/src/x.py", "docs/a.md"], [], REPO) == []


def test_full_mode_takes_no_focus_list() -> None:
    assert validate("full", ["a.py"], ["api:tests/test_commit_gate.py"], REPO)


def test_unknown_mode_is_rejected() -> None:
    assert validate("quick", ["a.md"], [], REPO)


def test_nothing_staged_is_rejected() -> None:
    assert validate("full", [], [], REPO)


def test_docs_mode_accepts_markdown_only() -> None:
    assert validate("docs", ["AGENTS.md", "docs/specs/S21/plan.md"], [], REPO) == []


@pytest.mark.parametrize(
    "path", ["tools/commit-checked.sh", "docs/results/x.json", "web/e2e/run.mjs", "a.md.py"]
)
def test_docs_mode_rejects_any_non_markdown_change(path: str) -> None:
    errors = validate("docs", ["docs/a.md", path], [], REPO)
    assert errors and path in errors[0]


def test_focused_mode_requires_named_tests() -> None:
    assert validate("focused", ["api/src/x.py"], [], REPO)


def test_focused_mode_accepts_existing_tests_in_known_places() -> None:
    focus = ["api:tests/test_commit_gate.py", "web:e2e/selector-fidelity.mjs"]
    assert validate("focused", ["api/src/x.py"], focus, REPO) == []


@pytest.mark.parametrize(
    "item",
    [
        "api:tests/missing_test.py",
        "api:src/nsched_api/app.py",
        "api:../tools/check.ps1",
        "api:/etc/passwd",
        "web:e2e/../package.json",
        "web:src/App.tsx",
        "shell:echo ok",
        "api:tests/test_commit_gate.py; rm -rf .",
        "tests/test_commit_gate.py",
    ],
)
def test_focused_mode_rejects_anything_but_a_test_file(item: str) -> None:
    errors = validate("focused", ["api/src/x.py"], [item], REPO)
    assert errors and item in errors[0]


def test_scope_trailer_names_the_mode_and_every_run() -> None:
    assert scope_trailer("full", []) == "Check-Scope: full (tools/check.ps1)"
    assert scope_trailer("docs", []).startswith("Check-Scope: docs")
    text = scope_trailer("focused", ["api:tests/test_a.py", "web:e2e/b.mjs"])
    lines = text.splitlines()
    assert lines[0].startswith("Check-Scope: focused")
    assert "not a full gate" in lines[0]
    assert lines[1:] == ["Check-Run: api tests/test_a.py", "Check-Run: web e2e/b.mjs"]


def test_scope_joins_an_existing_trailer_block() -> None:
    message = "fix: x\n\nBody.\n\nCo-Authored-By: A <a@example.com>\n"
    assert with_scope(message, "Check-Scope: full (tools/check.ps1)") == (
        "fix: x\n\nBody.\n\nCo-Authored-By: A <a@example.com>\n"
        "Check-Scope: full (tools/check.ps1)\n"
    )


def test_scope_starts_a_trailer_block_after_prose() -> None:
    assert with_scope("fix: x\n\nBody text here.", "Check-Scope: docs") == (
        "fix: x\n\nBody text here.\n\nCheck-Scope: docs\n"
    )


def test_message_that_already_claims_a_scope_is_rejected() -> None:
    with pytest.raises(ValueError):
        with_scope("fix: x\n\nCheck-Scope: full (tools/check.ps1)\n", "Check-Scope: docs")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def staged(tmp_path: Path) -> tuple[Path, str]:
    _git(tmp_path, "init", "-q")
    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    return tmp_path, _git(tmp_path, "write-tree")


def test_verify_accepts_an_untouched_snapshot(staged: tuple[Path, str]) -> None:
    repo, tree = staged
    assert verify_frozen(repo, tree) == []


def test_verify_rejects_an_edit_made_during_checks(staged: tuple[Path, str]) -> None:
    repo, tree = staged
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    assert verify_frozen(repo, tree)


def test_verify_rejects_a_new_untracked_file(staged: tuple[Path, str]) -> None:
    repo, tree = staged
    (repo / "b.txt").write_text("new\n", encoding="utf-8")
    assert verify_frozen(repo, tree)


def test_verify_rejects_an_unstaged_edit_listed_first(tmp_path: Path) -> None:
    # ' M a.txt' sorts before the staged 'A  b.txt'; its leading space must survive.
    _git(tmp_path, "init", "-q")
    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "x")
    (tmp_path / "b.txt").write_text("staged\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    tree = _git(tmp_path, "write-tree")
    (tmp_path / "a.txt").write_text("edited during checks\n", encoding="utf-8")
    assert verify_frozen(tmp_path, tree)


def test_verify_rejects_a_changed_index(staged: tuple[Path, str]) -> None:
    repo, tree = staged
    (repo / "c.txt").write_text("staged later\n", encoding="utf-8")
    _git(repo, "add", "c.txt")
    assert verify_frozen(repo, tree)
