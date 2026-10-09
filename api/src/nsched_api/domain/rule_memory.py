"""Rule memory (S05 AC-01 .. AC-03): confirmation stamps and validity windows."""

from __future__ import annotations

import copy
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from typing import Any

from nsched_api.domain.rules import RuleEntry

# Templates whose ``dates`` selector only narrows where the rule applies, so a
# validity window can be expressed exactly by intersecting it (S05-Q11). T10 is left
# out on purpose: a fairness ledger's dates define what it counts across periods.
CLIPPABLE = frozenset({"T02", "T08", "T11", "T12"})
ATTENTION_DAYS = 14


def stamp(
    entries: list[RuleEntry], previous: Iterable[RuleEntry], user_id: str, now: datetime
) -> list[RuleEntry]:
    """New or changed rules are confirmed by ``user_id`` now; unchanged ones keep their
    confirmation. Whatever the client sent in the confirmation fields is discarded."""
    before = {e.rule.get("id"): e for e in previous}
    out = []
    for e in entries:
        old = before.get(e.rule.get("id"))
        if old is not None and old.content() == e.content():
            by, at = old.meta.confirmed_by, old.meta.confirmed_at
        else:
            by, at = user_id, now
        out.append(
            e.model_copy(
                update={"meta": e.meta.model_copy(update={"confirmed_by": by, "confirmed_at": at})}
            )
        )
    return out


def _window(entry: RuleEntry, start: date, end: date) -> tuple[date, date] | None:
    first = max(start, entry.meta.valid_from or start)
    last = min(end, entry.meta.valid_until or end)
    return (first, last) if first <= last else None


def for_period(
    entries: Iterable[RuleEntry], start: date, end: date
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Engine rules in force during ``start .. end`` and notices for rules that apply
    to the whole period although their validity covers only part of it."""
    rules: list[dict[str, Any]] = []
    notices: list[dict[str, Any]] = []
    for entry in entries:
        window = _window(entry, start, end)
        if window is None:
            continue
        rule = copy.deepcopy(entry.rule)
        if window == (start, end):
            rules.append(rule)
            continue
        if rule.get("template") in CLIPPABLE:
            params = rule.setdefault("params", {})
            dates = params.get("dates") or {}
            first, last = window
            if isinstance(dates.get("range"), dict):
                first = max(first, date.fromisoformat(dates["range"]["start"]))
                last = min(last, date.fromisoformat(dates["range"]["end"]))
                if first > last:
                    continue
            params["dates"] = dates | {
                "range": {"start": first.isoformat(), "end": last.isoformat()}
            }
            rules.append(rule)
            continue
        rules.append(rule)
        first, last = window
        notices.append(
            {
                "rule_id": rule.get("id"),
                "business_label": rule.get("business_label"),
                "code": "RULE_PARTIAL_PERIOD",
                "valid_from": first.isoformat(),
                "valid_until": last.isoformat(),
                "message": f"这条规则只在 {first.isoformat()} 至 {last.isoformat()} 有效，"
                "这种规则不能按日期截断，本周期内按整个周期执行",
            }
        )
    return rules, notices


def attention(entries: Iterable[RuleEntry], today: date) -> list[dict[str, Any]]:
    """Rules that expired, expire within 14 days, or are due for review (AC-03)."""
    found = []
    horizon = today + timedelta(days=ATTENTION_DAYS - 1)
    for entry in entries:
        until, review = entry.meta.valid_until, entry.meta.review_on
        rule_id = entry.rule.get("id")
        if review and review <= today:
            found.append((review, 1, rule_id, "review_due"))
        if until and until < today:
            found.append((until, 0, rule_id, "expired"))
        elif until and until <= horizon:
            found.append((until, 2, rule_id, "expiring"))
    return [
        {"rule_id": rule_id, "kind": kind, "date": day.isoformat()}
        for day, _order, rule_id, kind in sorted(found, key=lambda f: (f[0], f[1]))
    ]
