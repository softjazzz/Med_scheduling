"""Tool catalog for the bridge (plan §5).

The bridge registers DSH tools from ``harness/tool-catalog.json`` and does not
need the business service to start. Regenerate after changing a tool:

    python -m nsched_api.ai.catalog            # writes harness/tool-catalog.json
    python -m nsched_api.ai.catalog --check    # fails if the file is out of date
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from nsched_api.ai.tools import INPUT_SCHEMA, REGISTRY, RESULT_SCHEMA

CATALOG_SCHEMA = "nsched-tool-catalog/v1"
DEFAULT_PATH = Path(__file__).resolve().parents[4] / "harness" / "tool-catalog.json"


def catalog() -> dict[str, Any]:
    return {
        "schema": CATALOG_SCHEMA,
        "input_schema": INPUT_SCHEMA,
        "result_schema": RESULT_SCHEMA,
        "tools": [t.catalog_entry() for t in sorted(REGISTRY.values(), key=lambda t: t.name)],
    }


def render() -> str:
    return json.dumps(catalog(), ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    path = DEFAULT_PATH
    if args[:1] == ["--check"]:
        current = path.read_text(encoding="utf-8") if path.exists() else ""
        if current != render():
            print(f"{path} is out of date; run python -m nsched_api.ai.catalog", file=sys.stderr)
            return 1
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(), encoding="utf-8", newline="\n")
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
