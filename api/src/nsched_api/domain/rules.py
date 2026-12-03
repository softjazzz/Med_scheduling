"""Rule set validation with the engine (S03 AC-17 .. AC-20, AC-15).

Rule sets are ward-level and period independent. They are validated against the
ward's current staff and shift types over a placeholder horizon. Issues that can
only be settled for a concrete period, or that depend on who is on staff at the
time, are warnings; all other issues block saving (S03-Q4).
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Literal

from nsched_engine.problem.issues import IssueCode
from nsched_engine.problem.models import StaffSelector
from nsched_engine.problem.validate import parse_problem
from nsched_engine.templates.params import RAW_SELECTOR_FIELDS
from pydantic import BaseModel, ConfigDict, Field

from nsched_api.db import Conn
from nsched_api.domain.config import engine_shift, engine_staff, load_shift_types, load_staff
from nsched_api.domain.issue_text import translate
from nsched_api.domain.ledgers import definitions
from nsched_api.domain.quality import GOV_SYSTEM_RULE_PREFIX, SEASON_SYSTEM_RULE_PREFIX
from nsched_api.domain.rule_privacy import hydrate_version
from nsched_api.errors import ApiError

WARNING_CODES = frozenset(
    {
        IssueCode.UNKNOWN_LABEL,
        IssueCode.UNKNOWN_POOL,
        IssueCode.EMPTY_SELECTION,
        IssueCode.DATE_OUT_OF_HORIZON,
        IssueCode.UNKNOWN_LEDGER,  # balances exist only once periods have rosters (S14)
    }
)
PLACEHOLDER_DAYS = 28
SourceLevel = Literal["national", "hospital", "ward", "personal"]
# How a rule came to be (S05-Q10): typed in, said in an interview, a confirmed history
# pattern, an answer to "why was this changed", a nurse's request, or a template.
Origin = Literal[
    "manual", "interview", "history_pattern", "change_followup", "nurse_request", "template"
]
CONFIRM_FIELDS = frozenset({"confirmed_by", "confirmed_at"})


class RuleMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_level: SourceLevel = "ward"
    reason: str | None = Field(default=None, max_length=200)
    origin: Origin = "manual"
    quote: str | None = Field(default=None, max_length=500)
    valid_from: date | None = None
    valid_until: date | None = None
    review_on: date | None = None
    reason_sensitive: bool = False
    # Written by the server on save (AC-01); values sent by clients are ignored.
    confirmed_by: str | None = Field(default=None, max_length=64)
    confirmed_at: datetime | None = None


class RuleEntry(BaseModel):
    """A stored rule: the engine rule instance plus business metadata."""

    model_config = ConfigDict(extra="forbid")

    rule: dict[str, Any]
    meta: RuleMeta = RuleMeta()
    # Read-only text returned by rule-set reads; accepted so that a read can be sent
    # back unchanged, never stored.
    description: str | None = Field(default=None, exclude=True)
    confirmed_by_name: str | None = Field(default=None, exclude=True)

    def content(self) -> dict[str, Any]:
        """Everything a confirmation vouches for: the rule and its metadata."""
        meta = self.meta.model_dump(mode="json", exclude=set(CONFIRM_FIELDS))
        return {"rule": self.rule, "meta": meta}


def needs_reason(rule: dict[str, Any]) -> bool:
    """Pairing rules and rules aimed at named individuals need a reason (S03-Q5)."""
    template = rule.get("template")
    if template == "T08":
        return True
    params = rule.get("params") or {}
    for field, selector in RAW_SELECTOR_FIELDS.get(str(template), {}).items():
        value = params.get(field)
        if selector is StaffSelector and isinstance(value, dict) and value.get("ids"):
            return True
    return False


_RULE_PATH = re.compile(r"^rules\[(\d+)\]")

# Selector conditions where an explicitly empty list selects nothing (S13-Q4).
# exclude_ids may be empty: excluding nobody is meaningful.
_LIST_CONDITIONS = frozenset(
    {
        "ids",
        "labels_any",
        "labels_all",
        "pools_any",
        "codes",
        "tags_any",
        "states",
        "sites",
        "dates",
        "weekdays",
        "monthly_nth_weekdays",
    }
)


def empty_lists(value: Any, path: str = "") -> list[str]:
    """Paths of selector conditions given as an explicitly empty list."""
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            here = f"{path}.{key}" if path else str(key)
            if key in _LIST_CONDITIONS and isinstance(item, list) and not item:
                found.append(here)
            else:
                found += empty_lists(item, here)
    elif isinstance(value, list):
        for i, item in enumerate(value):
            found += empty_lists(item, f"{path}[{i}]")
    return found


def validate_entries(
    conn: Conn,
    ward_id: uuid.UUID,
    entries: list[RuleEntry],
    *,
    start: date | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(errors, warnings), each ``{path, code, message, rule_id}``."""
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    def rule_id(i: int) -> str | None:
        value = entries[i].rule.get("id") if 0 <= i < len(entries) else None
        return value if isinstance(value, str) else None

    for i, entry in enumerate(entries):
        rid = rule_id(i)
        for reserved_prefix in (SEASON_SYSTEM_RULE_PREFIX, GOV_SYSTEM_RULE_PREFIX):
            if rid and rid.startswith(reserved_prefix):
                errors.append(
                    {
                        "path": f"rules[{i}].rule.id",
                        "code": "RESERVED_RULE_ID",
                        "message": f"规则编号不能使用系统保留前缀 {reserved_prefix}",
                        "rule_id": rid,
                    }
                )
                break
        if needs_reason(entry.rule) and not (entry.meta.reason or "").strip():
            errors.append(
                {
                    "path": f"rules[{i}].meta.reason",
                    "code": "RULE_REASON_REQUIRED",
                    "message": "配对类规则和针对个别人员的规则必须注明理由",
                    "rule_id": rule_id(i),
                }
            )
    for i, entry in enumerate(entries):
        first, last = entry.meta.valid_from, entry.meta.valid_until
        if first and last and last < first:
            errors.append(
                {
                    "path": f"rules[{i}].meta.valid_until",
                    "code": "RULE_VALIDITY_INVALID",
                    "message": "到期日不能早于生效日",
                    "rule_id": rule_id(i),
                }
            )
    for i, entry in enumerate(entries):
        for path in empty_lists(entry.rule.get("params")):
            errors.append(
                {
                    "path": f"rules[{i}].rule.params.{path}",
                    "code": "SELECTOR_EMPTY",
                    "message": "请至少选择一项；不需要这个条件时请选择“不限”",
                    "rule_id": rule_id(i),
                }
            )
    _defs, conflicts = definitions(e.rule for e in entries)
    for i, entry in enumerate(entries):
        key = (entry.rule.get("params") or {}).get("ledger_key")
        if entry.rule.get("template") == "T10" and key in conflicts:
            errors.append(
                {
                    "path": f"rules[{i}].rule.params.ledger_key",
                    "code": "LEDGER_KEY_CONFLICT",
                    "message": f"台账“{key}”在多条规则中统计的班次或日期不同，"
                    "请统一或改用不同的台账名称",
                    "rule_id": rule_id(i),
                }
            )
            conflicts = [k for k in conflicts if k != key]  # report each key once
    if not entries:
        return errors, warnings
    shifts = load_shift_types(conn, ward_id)
    if not shifts:
        errors.append(
            {
                "path": "rules",
                "code": "NO_SHIFT_TYPES",
                "message": "科室还没有班种",
                "rule_id": None,
            }
        )
        return errors, warnings
    first = start or date.today()
    problem = {
        "schema_version": "nsched-problem/v1",
        "horizon": {
            "start": first.isoformat(),
            "end": (first + timedelta(days=PLACEHOLDER_DAYS - 1)).isoformat(),
        },
        "shift_types": [engine_shift(r) for r in shifts],
        "staff": [engine_staff(r) for r in load_staff(conn, ward_id)],
        "rules": [e.rule for e in entries],
    }
    for issue in parse_problem(problem).issues:
        match = _RULE_PATH.match(issue.path)
        index = int(match.group(1)) if match else -1
        path = (
            f"rules[{index}].rule" + issue.path[match.end() :] if match else f"config.{issue.path}"
        )
        item = {
            "path": path,
            "code": str(issue.code),
            "message": translate(issue),
            "rule_id": rule_id(index),
        }
        (warnings if issue.code in WARNING_CODES else errors).append(item)
    return errors, warnings


def head_entries(
    conn: Conn, ward_id: uuid.UUID, *, private: bool = False
) -> tuple[int, list[RuleEntry]]:
    row = conn.execute(
        """
        SELECT r.tenant_id, r.ward_id, r.version, r.rules, r.note, r.private_fields, r.public_note
        FROM rule_set_version r
        JOIN ward w ON w.id = r.ward_id AND w.rule_set_version = r.version
        WHERE r.ward_id = %s
        """,
        (ward_id,),
    ).fetchone()
    if row is None:
        return 0, []
    row = hydrate_version(conn, row, private=private)
    return row["version"], [RuleEntry.model_validate(e) for e in row["rules"]]


def check_upper_rules_locked(previous: list[RuleEntry], incoming: list[RuleEntry]) -> None:
    """When strict monotonic governance is enabled, non-nursing_dept roles may not delete,
    downgrade, or tamper with existing ``national`` or ``hospital`` rules (S43 AC-08)."""
    locked_levels = ("national", "hospital")
    incoming_by_id: dict[str, RuleEntry] = {}
    for entry in incoming:
        rid = entry.rule.get("id")
        if isinstance(rid, str):
            incoming_by_id[rid] = entry

    violations: list[dict[str, str]] = []
    for prev in previous:
        if prev.meta.source_level not in locked_levels:
            continue
        rid = prev.rule.get("id")
        if not isinstance(rid, str):
            continue
        inc = incoming_by_id.get(rid)
        if inc is None:
            violations.append(
                {
                    "path": "rules",
                    "rule_id": rid,
                    "message": f"上层规则 {rid}（{prev.meta.source_level}）已锁定，不能删除",
                }
            )
            continue
        if (
            inc.meta.source_level != prev.meta.source_level
            or inc.rule != prev.rule
            or inc.meta.valid_from != prev.meta.valid_from
            or inc.meta.valid_until != prev.meta.valid_until
        ):
            violations.append(
                {
                    "path": "rules",
                    "rule_id": rid,
                    "message": f"上层规则 {rid}（{prev.meta.source_level}）已锁定，不能修改或降级",
                }
            )

    if violations:
        raise ApiError(
            403,
            "UPPER_RULE_LOCKED",
            "已启用「上层规则只能加严」，仅护理部可修改或删除国家/院级规则",
            "病区角色只能新增更严格的病区/个人规则，不可删改已有国家或院级规则",
            errors=violations,
        )


def ensure_rules_still_valid(conn: Conn, ward_id: uuid.UUID) -> None:
    """After a configuration change in this transaction, the current rule set must
    still validate without errors (S03-Q9, AC-15)."""
    _version, entries = head_entries(conn, ward_id)
    if not entries:
        return
    errors, _warnings = validate_entries(conn, ward_id, entries)
    if errors:
        raise ApiError(
            409,
            "RULES_WOULD_BREAK",
            "这个修改会让现有规则失效",
            "请先修改或删除下列规则，再修改人员或班种",
            errors,
        )
