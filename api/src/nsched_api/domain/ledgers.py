"""Cross-period fairness ledgers (PRD F9; S14 AC-01 .. AC-05).

A ledger is named by the ``ledger_key`` of fairness rules (T10) and counts the
cells those rules select. A balance is the opening count (if its date lies in
the window) plus the counts of the window's earlier periods, each taken from
that period's current roster and resolved against that period's own dates,
holidays and shift types (its stored input snapshot).
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from nsched_engine.problem.models import DateSelector, ShiftSelector
from nsched_engine.problem.validate import parse_problem
from nsched_engine.selectors import resolve_dates, resolve_shifts

from nsched_api.db import Conn
from nsched_api.domain.rosters import cells_to_roster

ROLLING_DAYS = 365


@dataclass(frozen=True)
class LedgerDef:
    key: str
    shifts: dict[str, Any]
    dates: dict[str, Any]
    rule_ids: tuple[str, ...]
    labels: tuple[str, ...]


def _canonical(value: Any) -> str:
    return json.dumps(value or {}, sort_keys=True, ensure_ascii=False)


def definitions(rules: Iterable[Mapping[str, Any]]) -> tuple[dict[str, LedgerDef], list[str]]:
    """Ledger definitions from fairness rules, and the keys defined inconsistently."""
    found: dict[str, LedgerDef] = {}
    conflicts: list[str] = []
    for rule in rules:
        params = rule.get("params") or {}
        key = params.get("ledger_key")
        if rule.get("template") != "T10" or not isinstance(key, str) or not key:
            continue
        shifts, dates = params.get("shifts") or {}, params.get("dates") or {}
        label = str(rule.get("business_label", ""))
        rule_id = str(rule.get("id", ""))
        if key not in found:
            found[key] = LedgerDef(key, shifts, dates, (rule_id,), (label,))
            continue
        current = found[key]
        if _canonical(current.shifts) != _canonical(shifts) or _canonical(
            current.dates
        ) != _canonical(dates):
            conflicts.append(key)
        found[key] = LedgerDef(
            key,
            current.shifts,
            current.dates,
            (*current.rule_ids, rule_id),
            (*current.labels, label),
        )
    return found, sorted(set(conflicts))


_IDENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")


def engine_key(name: str) -> str:
    """The engine identifies ledgers with ASCII identifiers; head nurses use any name
    (e.g. 夜班). Names that are already identifiers are kept for readability."""
    if _IDENT.match(name):
        return name
    return "ledger-" + hashlib.sha256(name.encode()).hexdigest()[:12]


def window_start(window: str, anchor: date) -> date:
    """Earliest period start that counts for a balance taken on ``anchor``."""
    if window == "rolling_12m":
        return anchor - timedelta(days=ROLLING_DAYS)
    return date(anchor.year, 1, 1)


def balances(
    conn: Conn,
    ward_id: uuid.UUID,
    before: date,
    ledgers: Mapping[str, LedgerDef],
    staff_codes: Iterable[str],
    anchor: date | None = None,
    *,
    published_only: bool = False,
) -> dict[str, dict[str, int]]:
    """Balances per ledger and person for periods starting before ``before``.

    ``anchor`` is the day the balance is for (default ``before``): a new period's
    first day, or the last day of a statistics range. The calendar-year window is
    the anchor's year, so a range ending on 31 December still counts that year.
    """
    codes = sorted(set(staff_codes))
    out = {key: dict.fromkeys(codes, 0) for key in ledgers}
    if not ledgers:
        return out
    ward = conn.execute("SELECT ledger_window FROM ward WHERE id = %s", (ward_id,)).fetchone()
    assert ward is not None
    first = window_start(ward["ledger_window"], anchor or before)

    # S14-Q4a: an opening applies only when its date lies inside the window and before
    # this balance; then it replaces the periods up to that date. Otherwise it is ignored
    # entirely: no opening count and no period excluded by its date.
    as_of: dict[str, date] = {}
    for row in conn.execute(
        "SELECT ledger_key, staff_code, count, as_of FROM ledger_opening "
        "WHERE ward_id = %s AND ledger_key = ANY(%s)",
        (ward_id, list(ledgers)),
    ).fetchall():
        if not first <= row["as_of"] < before:
            continue
        as_of[row["ledger_key"]] = row["as_of"]
        if row["staff_code"] in out[row["ledger_key"]]:
            out[row["ledger_key"]][row["staff_code"]] += row["count"]

    if published_only:
        periods = conn.execute(
            """
            SELECT p.start_date, v.cells, i.problem
            FROM schedule_period p
            JOIN roster_version v ON v.period_id = p.id
                 AND v.version = p.published_version
            JOIN solve_input i ON i.id = v.input_id
            WHERE p.ward_id = %s AND p.published_version IS NOT NULL
              AND p.start_date >= %s AND p.start_date < %s
            ORDER BY p.start_date
            """,
            (ward_id, first, before),
        ).fetchall()
    else:
        periods = conn.execute(
            """
            SELECT p.start_date, v.cells, i.problem
            FROM schedule_period p
            JOIN roster_version v ON v.period_id = p.id
                 AND v.version = coalesce(p.published_version, p.roster_version)
            JOIN solve_input i ON i.id = v.input_id
            WHERE p.ward_id = %s AND p.start_date >= %s AND p.start_date < %s
            ORDER BY p.start_date
            """,
            (ward_id, first, before),
        ).fetchall()
    for period in periods:
        parsed = parse_problem(period["problem"])
        if parsed.problem is None:
            continue
        problem = parsed.problem
        roster = cells_to_roster(period["cells"], period["start_date"])
        for key, ledger in ledgers.items():
            opening = as_of.get(key)
            if opening is not None and period["start_date"] <= opening:
                continue  # already covered by the opening balance (S14-Q4)
            shifts = resolve_shifts(ShiftSelector.model_validate(ledger.shifts), problem)
            days = resolve_dates(DateSelector.model_validate(ledger.dates), problem)
            for code in codes:
                out[key][code] += sum(1 for d in days if roster.get((code, d)) in shifts)
    return out
