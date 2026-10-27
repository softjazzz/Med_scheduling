"""Rules for the tiered commit gate (tools/commit-checked.sh, tools/commit-gate.ps1).

Three modes, chosen explicitly; full stays the default:

- ``full``: the complete repository check (tools/check.ps1).
- ``focused``: static checks plus named test files only. Every item must be an
  existing test file in a known place, so the mode cannot run arbitrary commands
  or silently skip everything.
- ``docs``: only Markdown changes; checks the staged diff, runs no tests or solver.

The scope actually checked is appended to every commit message, so a focused or
docs commit can never read as a full pass. After the checks, the staged tree and
the working tree must be exactly as they were checked: nothing is added afterwards.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

MODES = ("full", "focused", "docs")
# project prefix -> (test directory inside the project, accepted file suffixes)
FOCUS_ROOTS = {
    "engine": ("tests", (".py",)),
    "api": ("tests", (".py",)),
    "web": ("e2e", (".mjs",)),
}


def _focus_error(item: str, repo: Path) -> str | None:
    project, sep, raw = item.partition(":")
    if not sep or project not in FOCUS_ROOTS:
        return f"focus item {item!r} must be engine:/api:/web: followed by a test file"
    root, suffixes = FOCUS_ROOTS[project]
    path = PurePosixPath(raw)
    if (
        not raw
        or path.is_absolute()
        or ".." in path.parts
        or any(ch in raw for ch in ";&|$`<> \t\\")
        or not path.parts
        or path.parts[0] != root
        or path.suffix not in suffixes
    ):
        return f"focus item {item!r} is not a {project} test file under {root}/"
    if project != "web" and not path.name.startswith("test_"):
        return f"focus item {item!r} is not a pytest file (test_*.py)"
    if not (repo / project / path).is_file():
        return f"focus item {item!r} does not exist"
    return None


def validate(mode: str, changed: list[str], focus: list[str], repo: Path) -> list[str]:
    """Errors that forbid this gate run; an empty list means the run may proceed."""
    if mode not in MODES:
        return [f"unknown mode {mode!r}; use one of {', '.join(MODES)}"]
    if not changed:
        return ["nothing is staged to commit"]
    if mode == "full":
        return ["full mode takes no --focus list"] if focus else []
    if mode == "docs":
        if focus:
            return ["docs mode takes no --focus list"]
        other = [p for p in changed if PurePosixPath(p).suffix != ".md"]
        return [f"docs mode only allows Markdown changes: {', '.join(other)}"] if other else []
    if not focus:
        return ["focused mode needs at least one --focus test file"]
    return [error for item in focus if (error := _focus_error(item, repo))]


def scope_trailer(mode: str, focus: list[str]) -> str:
    """The commit-message lines that record what was actually checked."""
    if mode == "full":
        return "Check-Scope: full (tools/check.ps1)"
    if mode == "docs":
        return "Check-Scope: docs (staged diff check only; Markdown-only change; no tests run)"
    lines = ["Check-Scope: focused (static checks + listed tests; not a full gate)"]
    lines += [f"Check-Run: {item.replace(':', ' ', 1)}" for item in focus]
    return "\n".join(lines)


_TRAILER = re.compile(r"^[A-Za-z][A-Za-z0-9-]*: ")


def with_scope(message: str, trailer: str) -> str:
    """Append the scope to the message's trailer block (keeps Co-Authored-By trailers)."""
    if re.search(r"^Check-(Scope|Run):", message, re.MULTILINE):
        raise ValueError("the message already states a check scope; the gate writes it")
    body = message.rstrip()
    last = body.rsplit("\n\n", 1)[-1]
    in_block = "\n\n" in body and all(_TRAILER.match(line) for line in last.splitlines())
    return f"{body}{chr(10) if in_block else chr(10) * 2}{trailer}\n"


def _git(repo: Path, *args: str) -> str:
    # Trailing newline only: a status line starting with a space (' M path') is meaningful.
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.rstrip("\n")


def verify_frozen(repo: Path, tree: str) -> list[str]:
    """Errors when anything changed between staging and commit (index, files, new files)."""
    errors = []
    if _git(repo, "write-tree") != tree:
        errors.append("the staged content changed while the checks ran")
    status = _git(repo, "status", "--porcelain=v1", "--untracked-files=all")
    unverified = [line for line in status.splitlines() if line[1:2] != " "]
    if unverified:
        errors.append("unchecked changes appeared during the checks: " + "; ".join(unverified))
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "message"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--mode", required=True)
        cmd.add_argument("--focus", action="append", default=[])
        if name == "message":
            cmd.add_argument("--source", type=Path, required=True)
            cmd.add_argument("--out", type=Path, required=True)
    verify = sub.add_parser("verify")
    verify.add_argument("--tree", required=True)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[2]
    if args.command == "message":
        text = args.source.read_text(encoding="utf-8")
        trailer = scope_trailer(args.mode, args.focus)
        args.out.write_text(with_scope(text, trailer), encoding="utf-8", newline="\n")
        return
    if args.command == "validate":
        changed = _git(repo, "diff", "--cached", "--name-only").splitlines()
        errors = validate(args.mode, changed, args.focus, repo)
    else:
        errors = verify_frozen(repo, args.tree)
    for error in errors:
        print(f"commit gate: {error}", file=sys.stderr)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
