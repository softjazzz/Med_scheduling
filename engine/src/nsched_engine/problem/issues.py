"""Validation issue types."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class IssueCode(StrEnum):
    SCHEMA_INVALID = "SCHEMA_INVALID"
    HORIZON_TOO_LONG = "HORIZON_TOO_LONG"
    DATE_RANGE_INVERTED = "DATE_RANGE_INVERTED"
    DATE_OUT_OF_HORIZON = "DATE_OUT_OF_HORIZON"
    DUPLICATE_SHIFT_CODE = "DUPLICATE_SHIFT_CODE"
    DUPLICATE_STAFF_ID = "DUPLICATE_STAFF_ID"
    DUPLICATE_RULE_ID = "DUPLICATE_RULE_ID"
    DUPLICATE_FIXED = "DUPLICATE_FIXED"
    SEGMENT_ZERO_LENGTH = "SEGMENT_ZERO_LENGTH"
    SEGMENT_OVERLAP = "SEGMENT_OVERLAP"
    SHIFT_STATE_MISMATCH = "SHIFT_STATE_MISMATCH"
    UNKNOWN_SHIFT = "UNKNOWN_SHIFT"
    UNKNOWN_STAFF = "UNKNOWN_STAFF"
    UNKNOWN_LABEL = "UNKNOWN_LABEL"
    UNKNOWN_POOL = "UNKNOWN_POOL"
    UNKNOWN_TAG = "UNKNOWN_TAG"
    UNKNOWN_SITE = "UNKNOWN_SITE"
    UNSUPPORTED_TEMPLATE = "UNSUPPORTED_TEMPLATE"
    UNSUPPORTED_PRIORITY = "UNSUPPORTED_PRIORITY"
    PARAM_INVALID = "PARAM_INVALID"
    PARAM_OUT_OF_RANGE = "PARAM_OUT_OF_RANGE"
    EMPTY_SELECTION = "EMPTY_SELECTION"
    DUPLICATE_CELL = "DUPLICATE_CELL"
    HISTORY_OUT_OF_RANGE = "HISTORY_OUT_OF_RANGE"
    BASELINE_REQUIRED = "BASELINE_REQUIRED"
    UNKNOWN_LEDGER = "UNKNOWN_LEDGER"
    DUPLICATE_WARD_ID = "DUPLICATE_WARD_ID"
    UNKNOWN_WARD = "UNKNOWN_WARD"


@dataclass(frozen=True)
class ProblemIssue:
    code: IssueCode
    path: str
    message: str


def join_path(prefix: str, loc: tuple[int | str, ...]) -> str:
    """Render a pydantic-style location as ``a[0].b``."""
    path = prefix
    for part in loc:
        if isinstance(part, int):
            path += f"[{part}]"
        else:
            path += f".{part}" if path else str(part)
    return path
