"""The independent checker must not depend on compilation code (S01 AC-21)."""

from __future__ import annotations

import ast
from pathlib import Path

import nsched_engine

PACKAGE_ROOT = Path(nsched_engine.__file__).parent
FORBIDDEN = ("ortools", "nsched_engine.compile", "nsched_engine.solve")


def imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_checker_does_not_import_compilation_code() -> None:
    files = sorted((PACKAGE_ROOT / "check").rglob("*.py"))
    assert files, "check package not found"
    offenders = {
        f"{path.relative_to(PACKAGE_ROOT)} imports {name}"
        for path in files
        for name in imported_modules(path)
        if name.startswith(FORBIDDEN)
    }
    assert not offenders
