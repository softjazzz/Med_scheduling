"""Solve input snapshots (S07 AC-03 .. AC-06).

Assembles the engine's ``ScheduleProblem`` for a period from the ward's current
configuration, rule set, requests and the previous period's tail. Only staff
codes go in: no names, employee numbers or leave reasons (AC-04).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from nsched_engine.problem.models import StaffSelector
from nsched_engine.problem.validate import MAX_HISTORY_DAYS
from nsched_engine.templates.params import RAW_SELECTOR_FIELDS

from nsched_api.db import Conn
from nsched_api.domain.config import engine_shift, engine_staff, load_shift_types, load_staff
from nsched_api.domain.ledgers import balances, definitions, engine_key
from nsched_api.domain.rosters import cells_to_roster, load_head_cells
from nsched_api.domain.rule_memory import for_period
from nsched_api.domain.rules import head_entries


@dataclass(frozen=True)
class Snapshot:
    problem: dict[str, Any]
    rule_set_version: int
    config_version: int
    requests_version: int
    # Rules applied to the whole period although valid for part of it (S05-Q11).
    notices: list[dict[str, Any]] = field(default_factory=list)


def request_rules(requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Leave -> hard T04; wishes -> normal-priority T11 (S07-Q2)."""
    rules = []
    for r in requests:
        rid = f"req-{r['id'].hex[:12]}"
        staff = {"ids": [r["code"]]}
        span = {"start": r["start_date"].isoformat(), "end": r["end_date"].isoformat()}
        if r["kind"] == "leave":
            rules.append(
                {
                    "id": rid,
                    "template": "T04",
                    "business_label": "请假",
                    "params": {"staff": staff, "ranges": [span], "kind": "leave"},
                }
            )
            continue
        target = r["wish_target"]
        shifts = (
            {"codes": sorted(r["shift_codes"])}
            if target == "shifts"
            else {"states": ["work" if target == "work" else "rest"]}
        )
        rules.append(
            {
                "id": rid,
                "template": "T11",
                "priority": "normal",
                "business_label": "个人意愿",
                "params": {
                    "staff": staff,
                    "dates": {"range": span},
                    "shifts": shifts,
                    "kind": r["wish_mode"],
                },
            }
        )
    return rules


def site_rules(staff: list[dict[str, Any]], shifts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Staff limited to some sites may not work shifts of the other sites (S07-Q3)."""
    shift_sites = {s["site"] for s in shifts if s["site"]}
    rules = []
    for member in staff:
        if not member["sites"]:
            continue
        denied = sorted(shift_sites - set(member["sites"]))
        if denied:
            rules.append(
                {
                    "id": f"site-{member['code']}",
                    "template": "T03",
                    "business_label": "只去指定院区",
                    "params": {"staff": {"ids": [member["code"]]}, "shifts": {"sites": denied}},
                }
            )
    return rules


def prune_selectors(rules: list[dict[str, Any]], labels: set[str], pools: set[str]) -> None:
    """Drop labels / pools nobody holds from ``*_any`` staff selectors (S07-Q4).

    ``labels_any: [N3, N4]`` selects exactly the same people as ``[N3]`` when nobody
    holds N4. A selector left empty selects nobody, which the engine reports.
    """
    for rule in rules:
        params = rule.get("params") or {}
        for name, kind in RAW_SELECTOR_FIELDS.get(rule.get("template", ""), {}).items():
            selector = params.get(name)
            if kind is not StaffSelector or not isinstance(selector, dict):
                continue
            for key, held in (("labels_any", labels), ("pools_any", pools)):
                if isinstance(selector.get(key), list):
                    selector[key] = [v for v in selector[key] if v in held]


def history_tail(
    conn: Conn, ward_id: uuid.UUID, start: date, codes: set[str], shift_codes: set[str]
) -> list[dict[str, Any]]:
    """Last days of the adjacent previous period: its published roster, or its current
    one while unpublished (S07-Q5, S10-Q8)."""
    prev = conn.execute(
        "SELECT id, start_date, coalesce(published_version, roster_version) AS version "
        "FROM schedule_period WHERE ward_id = %s AND end_date = %s",
        (ward_id, start - timedelta(days=1)),
    ).fetchone()
    if prev is None or prev["version"] == 0:
        return []
    cells = load_head_cells(conn, prev["id"], prev["version"])
    roster = cells_to_roster(cells, prev["start_date"])
    first = start - timedelta(days=MAX_HISTORY_DAYS)
    return [
        {"staff_id": s, "date": d.isoformat(), "shift_code": code}
        for (s, d), code in sorted(roster.items())
        if d >= first and s in codes and code in shift_codes
    ]


def build(
    conn: Conn,
    ward_id: uuid.UUID,
    period: dict[str, Any],
    fixed: list[dict[str, Any]] | None = None,
    baseline: list[dict[str, Any]] | None = None,
    extra_rules: list[dict[str, Any]] | None = None,
) -> Snapshot:
    """``fixed``: locked or published cells (S08, S10) as engine ``Fixed`` entries;
    ``baseline`` and ``extra_rules`` serve gap repair (S10). Cells of people or shift
    types no longer in the configuration are left out."""
    ward = conn.execute(
        "SELECT timezone, config_version FROM ward WHERE id = %s", (ward_id,)
    ).fetchone()
    assert ward is not None
    shifts = load_shift_types(conn, ward_id)
    staff = load_staff(conn, ward_id)
    rule_set_version, entries = head_entries(conn, ward_id)
    requests = conn.execute(
        """
        SELECT r.id, r.kind, r.start_date, r.end_date, r.wish_mode, r.wish_target,
               r.shift_codes, s.code
        FROM period_request r JOIN staff s ON s.id = r.staff_id
        WHERE r.period_id = %s AND r.withdrawn_at IS NULL AND s.archived_at IS NULL
        ORDER BY r.created_at, r.id
        """,
        (period["id"],),
    ).fetchall()
    rules, notices = for_period(entries, period["start_date"], period["end_date"])
    prune_selectors(
        rules,
        {label for s in staff for label in s["labels"]},
        {pool for s in staff for pool in s["pools"]},
    )
    rules += site_rules(staff, shifts) + request_rules(requests) + list(extra_rules or [])
    codes = {s["code"] for s in staff}
    shift_codes = {s["code"] for s in shifts}

    def known(cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [c for c in cells if c["staff_id"] in codes and c["shift_code"] in shift_codes]

    problem: dict[str, Any] = {
        "schema_version": "nsched-problem/v1",
        "horizon": {
            "start": period["start_date"].isoformat(),
            "end": period["end_date"].isoformat(),
            "timezone": ward["timezone"],
            "holidays": sorted(d.isoformat() for d in period["holidays"]),
        },
        "shift_types": [engine_shift(s, on_date=period["start_date"]) for s in shifts],
        "staff": [engine_staff(s) for s in staff],
        "rules": rules,
        "history": {
            "tail": history_tail(
                conn, ward_id, period["start_date"], codes, {s["code"] for s in shifts}
            )
        },
    }
    ledger_defs, _conflicts = definitions(rules)
    if ledger_defs:
        found = balances(conn, ward_id, period["start_date"], ledger_defs, codes)
        problem["history"]["ledgers"] = {engine_key(k): v for k, v in found.items()}
        for rule in rules:
            params = rule.get("params") or {}
            if rule.get("template") == "T10" and params.get("ledger_key") in ledger_defs:
                params["ledger_key"] = engine_key(params["ledger_key"])
    if fixed:
        problem["fixed"] = known(fixed)
    if baseline:
        problem["baseline"] = known(baseline)
    return Snapshot(
        problem, rule_set_version, ward["config_version"], period["requests_version"], notices
    )
